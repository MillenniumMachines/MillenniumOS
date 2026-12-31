# FreeCAD Machine Post: Developer Notes

This document records implementation details and upstream behavior that are not needed for normal installation or machine setup. The user guide is in [README.md](README.md).

## Base-class responsibilities

The FreeCAD `PostProcessor` base class handles these features through the machine definition:

| Legacy behavior | Machine definition |
|---|---|
| argparse options | property schema and Machine editor |
| header and comments | `output.header.*`, `output.comments.*` |
| coordinate, feed, and spindle precision | `output.precision.*` |
| modal deduplication | `output.duplicates.*` |
| canned-cycle expansion | `processing.translate_drill_cycles` |
| G21/G90/G94 | `postprocessor.properties.preamble` |
| park and stop at end | `postprocessor.properties.postamble` |

## Post overrides

- `_expand_prefix` builds the job-specific M4005 version check, M4000 tool table, G6511 reference probe, G6600 WCS probing, and M7000 VSSC. It also appends the legacy closing sequence: `M9`, `G27`, `M7001`, `M9`, `M5.9`.
- `_convert_tool_change` emits a bare `T` word because firmware services tool changes; `M6` is suppressed.
- `_convert_spindle_command` adds the `.9` wait suffix so RRF blocks until the spindle reaches speed.
- `_convert_dwell` emits `G4 P` as `G4 S`. FreeCAD's `P` is in seconds, but RRF reads `G4 P` as milliseconds. This matters for translated `G82` cycles and for a non-zero `toolhead_wait` or `coolant_delay`.
- `_convert_fixture` parks before a WCS change, then optionally probes and emits M5011.
- `_check_spindle_started` refuses an operation that would move with the spindle stopped, unless `allow_zero_rpm` is on: a tool controller without a speed, or a WCS change after the tool change, where `G27` and `G6600` stop the spindle and FreeCAD writes no new tool change. The legacy post refuses the same jobs.
- `_convert_coolant_command` labels coolant commands inserted by FreeCAD.
- `_delay_leading_z`, called from `_expand_xy_before_z`, moves a leading Z-only approach after the first XY move, unless it goes up.
- `get_sanity_checks` warns about rotary axes without a rotation strategy or with a wrapping wrap strategy, Rotary Surface in Surface Speed feed mode, multiple spindles, and disabled version checks.
- `convert_command_to_gcode` writes each run of G1 moves that turn a rotary axis in `G93`, and switches back to `G94` before any other command except a comment; `_convert_item_commands` does the same before a literal G-code item. After the switch back the next feed move restates F, because RRF keeps no units-per-minute F through `G93`. See "Inverse-time feed" below.
- `_check_rotary_limits` refuses a move to a rotary angle outside the machine definition's limits, and `_check_rotary_feed_modes` refuses Rotary Surface in Surface Speed feed mode.
- `_reverse_rotary_surface`, called from `_expand_prefix`, negates the rotary angles of Rotary Surface operations. **It is a workaround for a FreeCAD bug and has to be removed when FreeCAD fixes it**; see "Rotary Surface direction" below.

Compatibility fixes:

- `format_parameter` trims trailing zeros, normalizes `-0`, and supports 26.x base methods with or without the `command_name` argument.
- `_expand_prefix` sets `PARAMETER_ORDER` to match legacy output. It must be set there because `apply_configuration_bundle()` replaces `self.values` during Stage 0.
- `_convert_rapid_move` removes `F` from `G0` and drops rapid moves whose axes were all deduplicated. The base class's `F_FOR_RAPID_MOVES` check is unreachable when `output.duplicates.parameters` is false.
- `_convert_arc_move` removes zero-valued `I`/`J`/`K` offsets, matching legacy output.
- `_convert_modal_command` drops `G80`, `G98`, and `G99`. RRF treats `G83` as one-shot with an explicit `R`; MillenniumOS does not support `G98` or `G99`.
- `_expand_xy_before_z` calls the base implementation first. In 26.3 the base only decomposes a combined XYZ move that comes first after a tool change; `_delay_leading_z` handles the rest. See "Approach ordering".

## Approach ordering

FreeCAD commonly emits `G0 Z5` followed by `G0 X.. Y..`. After a tool change, the machine is parked above the toolsetter. Descending before traversing can send the XY move through the toolsetter, so the post defers the leading pure-Z move until after the first XY move.

FreeCAD 26.3 follows the `G0 Z5` of some operations (Adaptive with a helix entry, Facing) with a combined `G0 X.. Y.. Z5`. Its own `xy_before_z_after_tool_change` only looks at the first move, so that rapid would drop on a diagonal from over the toolsetter. The post splits it into XY and then Z when it goes down. The tool counts as parked high after a change to another tool, after the first WCS, and after a rotary index with a Pre-Rotary Move. Elsewhere `_height_after` takes its height from the last Z, or from a drill cycle's `R`. A combined rapid from a lower or unknown height stays whole. FreeCAD #34783 (weekly-2026.12.23, not in 26.3) splits it after a tool change, but not after a rotary index.

FreeCAD follows every WCS but the first with its own `G0 Z` down to clearance height. The post writes that after `G27`, `G6600` and `M5011`, so before a tool change it would only take the old tool or the touch probe down first. `_expand_xy_before_z` drops it when a tool change comes before the next operation. Without one it stays, because the probe may stand lower than that; the post only accepts such a job with `allow_zero_rpm` on.

A leading Z that goes up keeps FreeCAD's order. If the next operation with the same tool has a higher clearance height, for example over a clamp, the tool rises first and then crosses. The legacy post crosses at the old height.

Any deferred move left at the end of an operation is emitted rather than dropped. The reorder runs during expansion, before axis-word deduplication, and applies regardless of `xy_before_z_after_tool_change`.

## Inverse-time feed

RRF 3.7 follows NIST rule A: when any linear axis moves, a `G94` F applies to the X/Y/Z distance alone, and a rotary-only move uses degrees per minute. In `G93` a move takes 1/F minutes, F is required on every `G1`, and each axis is still held to its `M203` speed. `G0` is not coordinated in CNC mode, so it needs no F in `G93`, but the post leaves `G93` before it anyway. Macros run in the caller's feed mode, so the post leaves `G93` before every literal item and tool change.

For a `G1` that turns a rotary axis, F = tool-tip feed / tool-tip path length:

- The feed is the move's F (machine_state.F, FreeCAD's mm/s × 60). With Rotary Surface's Axial Only feed mode that is the tool controller's horizontal feed, lowered near the centreline by the op's `MaxFeed` clamp. Surface Speed writes degrees per minute instead, so it is refused.
- The path is followed in the part's frame: the tool tip, interpolated linearly in X/Y/Z and A as the machine moves, is turned by −A about the axis's `rotation_vector` and the chord lengths are summed in steps of at most 1° (`rotary_tip_path`). That assumes work zero on the rotary centreline. The sign is the work-plane solver's (the rotary turns the part by +A); it only matters when the tip also moves around the axis, which Rotary Surface never does.
- The start is machine_state.previous and the end machine_state; a rotary `G1` from an unknown position is refused. A move whose tip doesn't move over the part (on the centreline) gets F99999.9999, as in the MOS-nxt Fusion post, and RRF runs it at the `M203` limits.

The code is the same as in the MOS-nxt machine post, where it has unit tests. Checked here by posting Rotary Surface jobs (Spiral, Rings and Parallel, a 24 mm shaft with a flat) on 26.3 and weekly-2026.12.02, which give the same output. Read with RRF's `G93` rule, every rotary move runs at the tool controller's feed at the tip. An indexed job and a 3-axis job post the same as before.

### Rotary Surface direction

Rotary Surface's angle sign is opposite to the work-plane solver's ([FreeCAD #34792](https://github.com/FreeCAD/FreeCAD/issues/34792)). `rotary_dropcutter.sample()` turns the part by −θ before dropping the cutter at +Z, and the generators emit A = θ, so at `A=θ` the operation cuts the material at +θ about the axis. The solver (`Path/Base/Generator/rotation.py`) turns the part by +A. On a shaft with a flat on +Y, an indexed operation on the flat posts `G0 A90`, while Rotary Surface reaches the flat's depth at A≡270°. Reversing the axis vector in the `.fcm` reverses both, so no machine setting lines them up.

The post therefore negates the rotary angles of Rotary Surface operations (`REVERSE_ROTARY_SURFACE`, `_reverse_rotary_surface`), found by the operation's proxy class `ObjectRotarySurface` and through dressups. It writes `(Rotary Surface: rotary angles reversed to match indexed operations)` after the operation's leading comments, and `get_sanity_checks` adds a note. With the reversal, the same shaft's Rotary Surface reaches the flat at A≡90°.

**When FreeCAD fixes #34792, the reversal must be removed**: with a fixed FreeCAD it is the reversal that mirrors the part. Set `REVERSE_ROTARY_SURFACE` to `False`, re-run the shaft check on a build with the fix, and decide how to treat older builds (a minimum build or a version check), since the post cannot tell from the path which convention produced it. The MOS-nxt post carries the same reversal, tracked in [MOS-nxt #112](https://github.com/MillenniumMachines/MOS-nxt/issues/112).

## Upstream FreeCAD behavior

FreeCAD 26.3's machine-post API is evolving. The machine post requires the 2026-09-02 weekly build or later.

### Duplicate suppression and tool changes

Before commit [`493bba9e42`](https://github.com/FreeCAD/FreeCAD/commit/493bba9e42), `GcodeProcessingUtils.suppress_redundant_axes_words()` suppressed repeated axes in output text and reset only at `M6`/`M06`. Since this post emits a bare `T` word, that reset was missed and a retract could be suppressed across a tool change. A sentinel-comment workaround was used in the old pipeline.

The command-stage deduplicator now recognizes tool-change commands and `ANNOT_MODAL_BARRIER` before conversion. The string-stage `_optimize_gcode()` hook was also removed; the post's approach reordering now runs in `_expand_xy_before_z`. `_reset_modal_state()` handles the separate conversion-stage suppression pass.

### Coolant commands

FreeCAD hardcodes coolant commands as `M7`/`M07`, `M8`/`M08`, and `M9`/`M09`. A non-standard command such as `M7.1` does not dispatch to `_convert_coolant_command()` or `_expand_coolant_delay()`. Making these constants post-overridable would support non-standard coolant modes.

## Machine-definition details

- FreeCAD inserts `M7`/`M8`/`M9` into the operation path based on `obj.CoolantMode`; the post only labels them.
- On 3-axis machines, many fields (including axis limits, velocity, and coolant properties) are descriptive rather than inputs to posted output. Keep them accurate for the editor, validator, and future versions.
- Spindle `min_rpm` and `max_rpm` are active: FreeCAD clamps speeds to that range and scales feeds to preserve chipload.
- `_make_postable(label, [])` does not create a deduplication barrier. A postable without a path does; an empty `Path` does not.
- `supported_commands` is substring-matched, so `M3` also matches `M30`.
- The `.fcm` validator checks axis limit ordering, kinematic chains, post resolution, property keys, and ignored keys.
- The definitions don't set `f_for_rapid_moves`. FreeCAD doesn't read it from `processing`, and since 26.3rc3 it is a post property that is off by default. `_convert_rapid_move()` drops `F` from every `G0` either way.
- `processing.filter_inefficient_moves` is currently unused upstream. Keep it `false`; `_optimize_g0()` is not called by `export2()` and `collapse_g0()` has no active caller.
- Command annotations include `ANNOT_MODAL_BARRIER`, `ANNOT_ALLOW_UNSUPPORTED`, and `ANNOT_NO_COLLAPSE_G0`.
- The `_Rotary` definitions set `machine.kinematics.rotation_strategy` to `post_transform`. It writes the same G-code as `dwo`, and FreeCAD 26.3 warns about `dwo` with an empty `post_rotary_move`, which MillenniumOS doesn't need. Builds before 26.3 and weekly-2026.12.09 refuse it. `dwo_supported` is derived from the strategy and saved as `false`.

## Validation notes

### Legacy comparison

Earlier comparisons across a profiling job, a large adaptive job, and a drilling job found these differences:

- Feed rounding: legacy truncates feed while the base rounds, e.g. `F919` versus `F920`.
- Feed placement: the machine post may emit a standalone `G1 F...` before the next move.
- Modal axes: the machine post omits unchanged axes that the legacy post reasserts; the tested motions were equivalent.
- One extra `M9` before `G27`: this is a no-op when coolant is already off and can be removed from `postprocessor.properties.postamble` for an exact match.

These comparisons predate FreeCAD commit `493bba9e42`, which moved suppression to `Path.Command` objects and changed when approach reordering runs. Re-run the comparisons on a current build before relying on those results.

### Coverage gaps

No job has exercised multiple fixtures/WCSs or probing operations; `_convert_fixture()`'s park-before-change branch and multiline return remain untested. Rotary support, indexed and continuous, is also untested on hardware. The README documents the operational limitations and dry-run guidance.