# -*- coding: utf-8 -*-
# MillenniumOS Postprocessor for FreeCAD -- machine-based post flow.
#
# Copyright (C)2022-2024 Millennium Machines
#
# This is a port of millennium_os_post.py (now millennium_os_legacy_post.py)
# onto the FreeCAD CAM machine-post API introduced in the 1.2/26.x CAM rework.
#
# Design assumptions carried over unchanged from the legacy post:
#
# - Complex functionality (tool changes, WCS probing, tool length setting) is
#   handled in firmware. This post emits a single macro call and lets RRF
#   decide how to service it.
# - Your G27 (Park) macro raises Z away from the work piece _before_ M5.
# - Macros and firmware are responsible for safety checks.
#
# What the base PostProcessor class now handles, so it is NOT reimplemented here:
#   header construction, line numbering, comment formatting, coordinate/feed
#   precision, modal deduplication, canned-cycle expansion, XY-before-Z
#   decomposition, spindle spin-up dwell, coolant dwell, rapid translation.
# Those are driven by the `output` and `processing` sections of the .fcm file.

from typing import Any, Dict, List
import inspect
import math
import re

from Path.Post.Processor import PostProcessor
import Constants
import Path
import FreeCAD

translate = FreeCAD.Qt.translate

Values = Dict[str, Any]

# Marks this module as a machine-flow post so Path.Preferences.classifyPostProcessor()
# reports "machine" and the Machine editor offers it in the postprocessor dropdown.
POST_TYPE = "machine"


class RELEASE:
    VERSION = "%%MOS_VERSION%%"
    VENDOR = "Millennium Machines"


class PROBE:
    AT_START = "AT_START"
    ON_CHANGE = "ON_CHANGE"
    NONE = "NONE"


class GCODES:
    PARK = "G27"
    HOME = "G28"
    PROBE_OPERATOR = "G6600"
    PROBE_REFERENCE_SURFACE = "G6511"


class MCODES:
    ADD_TOOL = "M4000"
    VERSION_CHECK = "M4005"
    ENABLE_ROTATION_COMPENSATION = "M5011"
    VSSC_ENABLE = "M7000"
    VSSC_DISABLE = "M7001"
    SHOW_DIALOG = "M3000"


# WCS G-code -> offset number, used to build probe calls.
WCS_OFFSETS = {
    "G54": 1,
    "G55": 2,
    "G56": 3,
    "G57": 4,
    "G58": 5,
    "G59": 6,
    "G59.1": 7,
    "G59.2": 8,
    "G59.3": 9,
}

# Spindle codes get a .9 suffix so RRF waits for the spindle to reach speed.
# Coolant M-codes are inserted into the operation Path by Path/Op/Base.py in
# FreeCAD 26.3, so the post never generates them -- it only labels them.
COOLANT_LABELS = {
    "M7": "Coolant on: Mist",
    "M07": "Coolant on: Mist",
    "M8": "Coolant on: Flood",
    "M08": "Coolant on: Flood",
    "M9": "Coolant off",
    "M09": "Coolant off",
}

TOOL_CHANGE = ("M6", "M06")
SPINDLE_START = ("M3", "M03", "M4", "M04")
SPINDLE_STOP = ("M5", "M05")
SPINDLE_WAIT_SUFFIX = ".9"

# Canned-cycle mode commands MillenniumOS does not implement. The legacy post
# drops G98/G99 via _UNSUPPORTED, and G80 never appears in its output because
# RepRapFirmware has no modal canned-cycle state to cancel -- G83 is one-shot.
UNSUPPORTED_MODAL = ("G80", "G98", "G99")

# Commands treated as motion when reordering the approach at operation start.
MOVE_COMMANDS = (
    "G0", "G00", "G1", "G01", "G2", "G02", "G3", "G03",
    "G73", "G81", "G82", "G83",
)
RAPID_MOVES = ("G0", "G00")
CANNED_CYCLES = ("G73", "G81", "G82", "G83")

# Tool height for the approach reordering where the tool is parked: above any Z a job uses.
PARKED = float("inf")

# Inverse-time feed for G1 moves that turn a rotary axis, such as FreeCAD's Rotary Surface
# operation. Whenever X, Y or Z moves, RRF applies a units-per-minute F to the linear distance
# alone, so on a move with little X or Z travel the rotary can turn far faster than the feed
# meant, up to its M203 limit. In G93 a move takes 1/F minutes instead, and RRF needs F on every
# G1. The post works that F out from the tool tip's path over the part.
FEED_INVERSE_TIME = "G93"
FEED_UNITS_PER_MINUTE = "G94"
LINEAR_MOVES = ("G1", "G01")
FEED_MOVES = LINEAR_MOVES + ("G2", "G02", "G3", "G03")
LINEAR_WORDS = ("X", "Y", "Z")
ROTARY_WORDS = ("A", "B", "C")
INVERSE_TIME_DECIMALS = 4
# F for a move whose tool tip hardly moves over the part, as on the rotary centreline. RRF still
# holds each axis to its M203 speed. The MOS-nxt Fusion post uses the same ceiling.
INVERSE_TIME_MAX = 99999.9999
# The tool-tip path is summed in steps of at most this many degrees.
ROTARY_PATH_STEP_DEG = 1.0
# Angles slightly outside an axis limit are rounding, not a problem.
ROTARY_LIMIT_TOLERANCE = 1e-6

# FreeCAD's Rotary Surface operation turns the rotary the opposite way to indexed operations
# (https://github.com/FreeCAD/FreeCAD/issues/34792). At angle A it cuts the material that the
# work-plane solver, and the MOS-nxt Fusion post, bring under the tool at -A, so a part that is
# not symmetric front to back would come out mirrored. Until FreeCAD fixes that, the post
# reverses the rotary angles of Rotary Surface operations so they turn like everything else.
#
# REMOVE WHEN FREECAD FIXES IT: with a fixed FreeCAD this reversal is what mirrors the part. Set
# it to False then, and decide how to treat older FreeCAD builds. The MOS-nxt post carries the
# same reversal, tracked in https://github.com/MillenniumMachines/MOS-nxt/issues/112.
REVERSE_ROTARY_SURFACE = True
ROTARY_SURFACE_REVERSED_COMMENT = (
    "(Rotary Surface: rotary angles reversed to match indexed operations)"
)

# MillenniumOS custom codes must appear in supported_commands or
# convert_command_to_gcode() raises CAMValueError.
MOS_EXTRA_COMMANDS = [
    "G27",
    "G6511",
    "G6600",
    "M3.9",
    "M4.9",
    "M5.9",
    "M3000",
    "M4000",
    "M4005",
    "M5011",
    "M7000",
    "M7001",
]


def rotate_about(point, axis, degrees):
    """`point` turned by `degrees` about the unit vector `axis` through the origin.

    Right-hand rule.
    """
    x, y, z = point
    ux, uy, uz = axis
    c = math.cos(math.radians(degrees))
    s = math.sin(math.radians(degrees))
    dot = ux * x + uy * y + uz * z
    return (
        x * c + (uy * z - uz * y) * s + ux * dot * (1 - c),
        y * c + (uz * x - ux * z) * s + uy * dot * (1 - c),
        z * c + (ux * y - uy * x) * s + uz * dot * (1 - c),
    )


def rotary_tip_path(start, end, sweep, axis):
    """Length of the tool tip's path over the part for a G1 that turns one rotary axis.

    `start` and `end` are the tip's work coordinates (X, Y, Z), `sweep` is how far the axis
    turns in degrees, and `axis` is its unit vector. The rotary centreline must pass through
    work zero. The machine moves every axis in step, so the tip is followed in the part's frame.
    The rotary turns the part by +A about its axis, as FreeCAD's work-plane solver has it, so
    the tip at work position p and angle a sits at p turned by -a. The sign only matters when
    the tip also moves around the axis.
    """
    steps = max(1, math.ceil(abs(sweep) / ROTARY_PATH_STEP_DEG))
    length = 0.0
    previous = tuple(start)
    for i in range(1, steps + 1):
        t = i / steps
        point = tuple(s + (e - s) * t for s, e in zip(start, end))
        here = rotate_about(point, axis, -sweep * t)
        length += math.dist(previous, here)
        previous = here
    return length


def inverse_time_word(feed_per_minute, length):
    """The F word value of a G93 move of tool-tip `length` at `feed_per_minute`, in the same unit.

    It is 1 / (minutes the move takes), so a longer path gives a smaller F.
    """
    value = INVERSE_TIME_MAX if length <= 1e-9 else min(feed_per_minute / length, INVERSE_TIME_MAX)
    text = f"{value:.{INVERSE_TIME_DECIMALS}f}".rstrip("0").rstrip(".")
    if float(text) <= 0:  # a move of more than 20000 minutes still needs a positive F
        text = f"{10 ** -INVERSE_TIME_DECIMALS:.{INVERSE_TIME_DECIMALS}f}"
    return text


def is_rotary_surface(op):
    """True for FreeCAD's Rotary Surface operation."""
    return type(getattr(op, "Proxy", None)).__name__ == "ObjectRotarySurface"


def reverse_rotary_angles(commands):
    """`commands` with every rotary angle negated; commands without one are passed through."""
    result = []
    for command in commands:
        params = command.Parameters
        if not any(word in params for word in ROTARY_WORDS):
            result.append(command)
            continue
        reversed_params = {
            word: (-value or 0.0) if word in ROTARY_WORDS else value  # no -0.0
            for word, value in params.items()
        }
        result.append(Path.Command(command.Name, reversed_params, dict(command.Annotations)))
    return result


def rotary_feed_mode_problem(op):
    """Why `op` can't be posted with inverse-time feeds, or None.

    Rotary Surface's Feed Mode "Surface Speed" writes F as degrees per minute for a controller
    that reads it that way on rotary moves. The post reads F as the tool-tip feed, so that F
    would run several times too fast at small radii.
    """
    if not is_rotary_surface(op):
        return None
    if str(getattr(op, "FeedMode", "")) != "SurfaceSpeed":
        return None
    return (
        f"{getattr(op, 'Label', 'Rotary Surface')}: Feed Mode 'Surface Speed' writes F in "
        "degrees per minute, but the post takes F as the tool-tip feed to work out its "
        "inverse-time (G93) feeds. Set Feed Mode to Axial Only."
    )


def rrf_safe_string(s):
    """RRF strings disallow some characters; quotes must be doubled."""
    return re.sub(r'([^"0-9a-z\.:,=_\-\s])', "", s, flags=re.IGNORECASE).replace('"', '""')


class MillenniumOSMachine(PostProcessor):
    """MillenniumOS post processor using the machine-based flow."""

    # How a tilted work plane is posted. Both write G0 A<angle> and the path
    # rotated into the machine frame. Post transform says that nothing on the
    # control follows the table, which is true of MillenniumOS: work zero sits
    # on the rotary centreline. FreeCAD 26.3 and the weeklies from 2026.12.09
    # accept it, and warn under DWO that the Post-Rotary Move is empty; earlier
    # builds (26.3rc1 to rc3) refuse it. DWO stays for definitions made before
    # the rotary definitions moved to post transform.
    ROTATION_STRATEGIES = ("dwo", "post_transform")

    # ------------------------------------------------------------------
    # Property schema
    # ------------------------------------------------------------------

    @classmethod
    def get_common_property_schema(cls):
        """Override base defaults with MillenniumOS values."""
        common_props = super().get_common_property_schema()

        for prop in common_props:
            name = prop["name"]
            if name == "file_extension":
                prop["default"] = "gcode"
            elif name == "supports_tool_radius_compensation":
                # MOS does not use G41/G42; compensation happens in CAM.
                prop["default"] = False
            elif name == "supported_commands":
                existing = prop["default"].split("\n")
                prop["default"] = "\n".join(existing + MOS_EXTRA_COMMANDS)
            elif name == "drill_cycles_to_translate":
                # MillenniumOS/RRF implements G73/G81/G83 natively -- verified in
                # legacy output, which emits "G83 F99 Q4.05 R3 Z-43.468" unexpanded.
                # Leave empty so the base class passes canned cycles through.
                prop["default"] = ""
            elif name == "preamble":
                # Movement configuration only. Everything else that the legacy
                # post emitted up front is built in _expand_prefix() because it
                # depends on the job (tool table, used WCSs).
                # G21 is emitted separately by _collect_unit_command() from
                # output.units, so including it here would duplicate it.
                prop["default"] = "G90\nG94"
            elif name == "postamble":
                # Park first: G27 lifts Z clear before stopping the spindle.
                prop["default"] = "M9\nG27"
            elif name == "safetyblock":
                prop["default"] = ""

        return common_props

    @classmethod
    def get_property_schema(cls):
        """MillenniumOS-specific properties, editable in the Machine editor."""
        return [
            {
                "name": "mos_version",
                "type": "string",
                "label": translate("CAM", "MillenniumOS Version"),
                "default": RELEASE.VERSION,
                "help": translate(
                    "CAM",
                    "MillenniumOS version this post targets. Emitted in the M4005 "
                    "version check so firmware can refuse mismatched G-code.",
                ),
            },
            {
                "name": "version_check",
                "type": "bool",
                "label": translate("CAM", "Version Check"),
                "default": True,
                "help": translate(
                    "CAM",
                    "Emit M4005 to verify the MillenniumOS version installed in RRF "
                    "matches the version this post targets.",
                ),
            },
            {
                "name": "output_tools",
                "type": "bool",
                "label": translate("CAM", "Output Tool Details"),
                "default": True,
                "help": translate(
                    "CAM",
                    "Emit M4000 tool definitions in the preamble. Disabling this makes "
                    "tool changes considerably harder for the operator.",
                ),
            },
            {
                "name": "output_job_setup",
                "type": "bool",
                "label": translate("CAM", "Output Job Setup"),
                "default": True,
                "help": translate(
                    "CAM",
                    "Emit supplemental setup commands (homing, reference surface probe, "
                    "WCS probing). Disable to drive setup manually.",
                ),
            },
            {
                "name": "home_before_start",
                "type": "bool",
                "label": translate("CAM", "Home Before Start"),
                "default": False,
                "help": translate("CAM", "Emit G28 to home all axes before any operations."),
            },
            {
                "name": "probe_mode",
                "type": "choice",
                "runtime": True,
                "label": translate("CAM", "WCS Probing Mode"),
                "default": PROBE.ON_CHANGE,
                "choices": [PROBE.AT_START, PROBE.ON_CHANGE, PROBE.NONE],
                "help": translate(
                    "CAM",
                    "AT_START probes every used WCS up front; ON_CHANGE probes each WCS "
                    "just before switching into it; NONE skips probing entirely.",
                ),
            },
            {
                "name": "allow_zero_rpm",
                "type": "bool",
                "label": translate("CAM", "Allow Zero RPM"),
                "default": False,
                "help": translate(
                    "CAM",
                    "Permit posting operations with a stationary spindle. Useful for "
                    "drag knives; leave disabled for milling.",
                ),
            },
            {
                "name": "vssc",
                "type": "bool",
                "runtime": True,
                "label": translate("CAM", "Variable Spindle Speed Control"),
                "default": True,
                "help": translate(
                    "CAM",
                    "Vary spindle speed around the requested RPM to avoid harmonic "
                    "resonance between tool and work piece.",
                ),
            },
            {
                "name": "vssc_period",
                "type": "int",
                "runtime": True,
                "label": translate("CAM", "VSSC Period (ms)"),
                "default": 4000,
                "min": 100,
                "max": 60000,
                "help": translate("CAM", "Period over which RPM is varied, in milliseconds."),
            },
            {
                "name": "vssc_variance",
                "type": "int",
                "runtime": True,
                "label": translate("CAM", "VSSC Variance (RPM)"),
                "default": 200,
                "min": 0,
                "max": 5000,
                "help": translate("CAM", "Variance around target RPM when VSSC is enabled."),
            },
        ]

    # ------------------------------------------------------------------
    # Construction
    # ------------------------------------------------------------------

    def __init__(
        self,
        job,
        tooltip=translate("CAM", "MillenniumOS post processor (machine flow)"),
        tooltipargs=[],
        units="Metric",
    ) -> None:
        super().__init__(job=job, tooltip=tooltip, tooltipargs=tooltipargs, units=units)
        self._used_wcs: List[int] = []
        self._active_wcs = False
        # Inverse-time feed state: whether the output is in G93, and whether the next feed move
        # must restate its units-per-minute F after the switch back to G94.
        self._inverse_time = False
        self._restate_feed = False
        Path.Log.debug("MillenniumOS machine post processor initialized.")

    def init_values(self, values: Values) -> None:
        super().init_values(values)
        values["POSTPROCESSOR_FILE_NAME"] = __name__


    # ------------------------------------------------------------------
    # Number formatting
    # ------------------------------------------------------------------

    #: Cached arity check for the base format_parameter(). The command_name
    #: argument was added partway through the 26.x CAM rework, so builds differ.
    _parent_takes_command_name = None

    @classmethod
    def _parent_format_accepts_command_name(cls):
        if cls._parent_takes_command_name is None:
            try:
                params = inspect.signature(
                    super(MillenniumOSMachine, cls).format_parameter
                ).parameters
                cls._parent_takes_command_name = "command_name" in params or any(
                    p.kind in (p.VAR_POSITIONAL, p.VAR_KEYWORD) for p in params.values()
                )
            except (TypeError, ValueError):
                cls._parent_takes_command_name = False
        return cls._parent_takes_command_name

    def format_parameter(self, param_name, value, command_name=None):
        """Strip trailing zeros and normalise negative zero.

        The base class emits fixed-precision values (X141.500, F1096.0). The
        legacy post stripped trailing zeros and the decimal point, and mapped
        "-0" to "0", giving X141.5 / F1096 / X0. Reproduce that so output is
        diffable against the legacy post and stays readable on the DWC console.
        """
        if self._parent_format_accepts_command_name():
            formatted = super().format_parameter(param_name, value, command_name)
        else:
            formatted = super().format_parameter(param_name, value)

        if not isinstance(formatted, str):
            return formatted

        if "." in formatted:
            formatted = formatted.rstrip("0").rstrip(".")

        if formatted == "-0":
            formatted = "0"

        return formatted

    # ------------------------------------------------------------------
    # Header sanitisation
    # ------------------------------------------------------------------

    @classmethod
    def _sanitize_comment_text(cls, value):
        """Replace round brackets so text cannot break out of a G-code comment.

        Recurses into the lists and tuples the header builder stores (tools are
        (number, label) pairs, fixtures and notes are plain lists).
        """
        if isinstance(value, str):
            return value.replace("(", "[").replace(")", "]")
        if isinstance(value, list):
            return [cls._sanitize_comment_text(v) for v in value]
        if isinstance(value, tuple):
            return tuple(cls._sanitize_comment_text(v) for v in value)
        return value

    def _build_header(self, postables):
        """Strip round brackets out of every header value before it is emitted.

        Upstream builds each header line as Path.Command(f"(Machine: {name})"),
        and Path.Command drops a nested "(" while keeping its ")". A machine
        named "Milo V1.6 (beta)" therefore lands in the file as
        "(Machine: Milo V1.6 beta])" -- the name is mangled and the comment is
        briefly unbalanced. The same applies to any user-supplied text that
        reaches the header: tool labels, document names and the project file
        path, none of which we control.

        Sanitising the populated builder rather than reimplementing
        _build_header means new upstream header fields are covered too, since
        this walks whatever the builder ended up holding.
        """
        header = super()._build_header(postables)
        for name, value in vars(header).items():
            setattr(header, name, self._sanitize_comment_text(value))
        return header

    # ------------------------------------------------------------------
    # Preamble construction
    # ------------------------------------------------------------------

    def _collect_tools(self, postables):
        """Walk the postable list and gather tool definitions for M4000.

        Returns an ordered dict of tool_number -> {name, radius}.
        """
        tools: Dict[int, Dict[str, Any]] = {}

        for _section_name, sublist in postables:
            for item in sublist:
                if item.item_type != "tool_controller":
                    continue

                number = item.data.get("tool_number")
                if number is None:
                    continue

                tc = item.source
                tool = getattr(tc, "Tool", None)
                if tool is None:
                    continue

                radius = float(tool.Diameter.getValueAs("mm")) / 2.0
                name = item.label.replace("TC: ", "").strip()

                if number in tools and tools[number]["name"] != name:
                    raise ValueError(
                        f"Duplicate tool index {number} with different descriptions"
                    )

                tools[number] = {"name": name, "radius": radius}

        return tools

    def _collect_used_wcs(self, postables):
        """Collect the WCS offsets referenced by fixture items, in first-use order."""
        used: List[int] = []

        for _section_name, sublist in postables:
            for item in sublist:
                if item.item_type != "fixture" or not item.path:
                    continue
                for cmd in item.path.Commands:
                    offset = WCS_OFFSETS.get(cmd.Name)
                    if offset is not None and offset not in used:
                        used.append(offset)

        return used

    def _check_rotary_feed_modes(self, postables):
        """Refuse an operation whose F the inverse-time feeds can't use.

        See rotary_feed_mode_problem().
        """
        for _, sublist in postables:
            for item in sublist:
                if getattr(item, "item_type", None) != "operation":
                    continue
                message = rotary_feed_mode_problem(self._wrapped_op(getattr(item, "source", None)))
                if message:
                    raise ValueError(message)

    def _reverse_rotary_surface(self, postables):
        """Reverse the rotary angles of Rotary Surface operations, see REVERSE_ROTARY_SURFACE.

        Runs before anything reads the angles: the limit check, the duplicate suppression and
        the inverse-time feeds all see the reversed values. A comment after the operation's
        leading comments says so in the output.
        """
        if not REVERSE_ROTARY_SURFACE:
            return
        for _, sublist in postables:
            for item in sublist:
                if getattr(item, "item_type", None) != "operation":
                    continue
                if not is_rotary_surface(self._wrapped_op(getattr(item, "source", None))):
                    continue
                commands = list(item.path.Commands) if getattr(item, "path", None) else []
                if not commands:
                    continue
                lead = 0
                while lead < len(commands) and commands[lead].Name.startswith("("):
                    lead += 1
                item.path = Path.Path(
                    commands[:lead]
                    + [Path.Command(ROTARY_SURFACE_REVERSED_COMMENT)]
                    + reverse_rotary_angles(commands[lead:])
                )

    @staticmethod
    def _wrapped_op(obj):
        """`obj`, or for a dressup the operation it wraps (None if there is none)."""
        for _ in range(10):  # dressups of dressups, but never a loop
            if obj is None or hasattr(obj, "ToolController"):
                break
            base = getattr(obj, "Base", None)
            obj = None if isinstance(base, (list, tuple)) else base
        return obj

    def _check_spindle_started(self, postables):
        """Refuse an operation that would move with the spindle stopped.

        Allow Zero RPM turns this off, for a drag knife. The spindle is stopped by a tool
        controller without a speed, and by a WCS change after the tool change: the park
        (G27) that _convert_fixture() writes stops it, and probing (G6600) can also leave
        the touch probe in it. FreeCAD writes no new tool change for either.
        """
        if self.values.get("ALLOW_ZERO_RPM"):
            return

        probes = self.values.get("PROBE_MODE") == PROBE.ON_CHANGE
        wcs_selected = False
        for _, sublist in postables:
            started = False
            reason = "Nothing before it starts the spindle."
            for item in sublist:
                path = getattr(item, "path", None)
                for command in path.Commands if path else ():
                    name = command.Name
                    if name in WCS_OFFSETS:
                        if wcs_selected or probes:
                            started = False
                            reason = (
                                f"The change to {name} before it stops the spindle, and nothing "
                                "starts it again. Set the job's output to be ordered by Fixture. "
                                "If it already is, post one WCS at a time."
                            )
                        wcs_selected = True
                    elif name in TOOL_CHANGE:
                        started = False
                        reason = (
                            f"{item.label} has no spindle speed, or its tool has no spindle "
                            "direction. If that is intended, as for a drag knife, turn on Allow "
                            "Zero RPM in the machine definition."
                        )
                    elif name in SPINDLE_START and command.Parameters.get("S", 0) > 0:
                        started = True
                    elif name in SPINDLE_STOP:
                        started = False
                        reason = f"{item.label} stops the spindle, and nothing starts it again."
                    elif (
                        name in MOVE_COMMANDS and not started and item.item_type == "operation"
                    ):
                        raise ValueError(
                            f"Spindle not started before operation {item.label}. {reason}"
                        )

    def _expand_prefix(self, postables):
        """Prepend MillenniumOS job setup ahead of the standard preamble.

        The base class emits SAFETYBLOCK, header, PREAMBLE, units and PRE_JOB.
        We build the job-dependent MOS block (version check, tool table, setup
        probing, VSSC) and prepend it to PREAMBLE so ordering is preserved.
        """
        # The legacy post iterated Path.Command.Parameters directly, which
        # FreeCAD stores alphabetically. Verified against legacy output:
        #   G3 F1096 I-8.839 J8.839 X141.5 Y-51 Z-0.6
        #   G83 F99 Q4.05 R3 Z-43.468
        # The base default is X,Y,Z,A,B,C,F,I,J,K,R,Q,P,S,T, which reorders
        # every motion line. Set here rather than in init_values() because
        # apply_configuration_bundle() resets self.values wholesale in Stage 0.
        self.values["PARAMETER_ORDER"] = [
            "A", "B", "C", "F", "H", "I", "J", "K", "L",
            "P", "Q", "R", "S", "T", "X", "Y", "Z",
        ]

        self._used_wcs = self._collect_used_wcs(postables)
        self._check_rotary_feed_modes(postables)
        self._reverse_rotary_surface(postables)
        self._check_spindle_started(postables)

        lines: List[str] = []

        lines.append("(WARNING: generated for a specific RRF/MillenniumOS configuration.)")
        lines.append("(That firmware implements safety checks and spindle controls this)")
        lines.append("(G-code assumes exist. DO NOT run on a machine without them.)")

        if self.values.get("VERSION_CHECK"):
            version = str(self.values.get("MOS_VERSION", RELEASE.VERSION))
            if "%%" in version:
                raise ValueError(
                    "mos_version is still the build placeholder "
                    f"({version!r}). Set it in the machine definition to the "
                    "MillenniumOS version installed in firmware."
                )
            version = rrf_safe_string(version)
            lines.append("(Check MillenniumOS version matches post-processor version)")
            lines.append(f'{MCODES.VERSION_CHECK} V"{version}"')

        if self.values.get("OUTPUT_TOOLS"):
            tools = self._collect_tools(postables)
            if tools:
                lines.append("(Pass tool details to firmware)")
                for number, tool in tools.items():
                    name = rrf_safe_string(tool["name"][:32])
                    radius = f'{tool["radius"]:.3f}'.rstrip("0").rstrip(".")
                    lines.append(
                        f'{MCODES.ADD_TOOL} P{int(number)} R{radius} S"{name}"'
                    )

        if self.values.get("OUTPUT_JOB_SETUP"):
            if self.values.get("HOME_BEFORE_START"):
                lines.append("(Home before start)")
                lines.append(GCODES.HOME)

            lines.append("(Probe reference surface if necessary)")
            lines.append(GCODES.PROBE_REFERENCE_SURFACE)

            probe_mode = self.values.get("PROBE_MODE", PROBE.ON_CHANGE)
            lines.append(f"(WCS Probing Mode: {probe_mode})")

            if probe_mode == PROBE.AT_START:
                for wcs in self._used_wcs:
                    lines.append(f"(Probe origin and save in WCS {wcs})")
                    lines.append(f"{GCODES.PROBE_OPERATOR} W{wcs}")

        if self.values.get("VSSC"):
            period = int(self.values.get("VSSC_PERIOD", 4000))
            variance = int(self.values.get("VSSC_VARIANCE", 200))
            lines.append("(Enable Variable Spindle Speed Control)")
            lines.append(f"{MCODES.VSSC_ENABLE} P{period} V{variance}")

        mos_block = "\n".join(lines)

        existing = self.values.get("PREAMBLE") or ""
        self.values["PREAMBLE"] = f"{mos_block}\n{existing}" if existing else mos_block

        # Trailing block, appended after the configured postamble so the order
        # matches the legacy post: coolant off, park, VSSC off, coolant off, spindle off.
        tail: List[str] = []

        # Bring the rotary back to zero once the configured postamble has parked
        # (G27 raises Z away from the work first), so the next program starts from
        # a known pose. This mirrors the Fusion post, which also resets the rotary
        # only after the park. Nothing else in this post moves a rotary axis: the
        # base class emits the positioning moves from the machine's solved angles.
        rotary = sorted(getattr(self._machine, "rotary_axes", {}) or {}) if self._machine else []
        if rotary:
            tail.append("(Reset rotary axes to zero)")
            tail.append("G0 " + " ".join(f"{axis}0" for axis in rotary))

        if self.values.get("VSSC"):
            tail.append("(Disable Variable Spindle Speed Control)")
            tail.append(MCODES.VSSC_DISABLE)
        tail.append("(Double-check coolant is off!)")
        tail.append("M9")
        tail.append("(Double-check spindle is stopped!)")
        tail.append(f"M5{SPINDLE_WAIT_SUFFIX}")

        existing_post = self.values.get("POSTAMBLE") or ""
        tail_block = "\n".join(tail)
        self.values["POSTAMBLE"] = (
            f"{existing_post}\n{tail_block}" if existing_post else tail_block
        )

        super()._expand_prefix(postables)

    # ------------------------------------------------------------------
    # Expansion-stage hooks
    # ------------------------------------------------------------------

    @staticmethod
    def _height_after(commands, height):
        """The Z the tool stands at after `commands`: a Z in the WCS, PARKED, or None if unknown."""
        for command in commands:
            params = command.Parameters
            if command.Name in ("G27", "G28", "G30", "G53"):
                height = None  # machine coordinates, or a macro
            elif command.Name in CANNED_CYCLES:
                # G99 ends at R and G98 at or above it. Z is the bottom of the hole.
                height = params.get("R")
            elif command.Name in MOVE_COMMANDS:
                height = params.get("Z", height)
        return height

    @staticmethod
    def _tool_change_next(items):
        """True if a tool change comes before the next operation in `items`."""
        for item in items:
            item_type = getattr(item, "item_type", None)
            if item_type in ("tool_controller", "operation"):
                return item_type == "tool_controller"
        return False

    @staticmethod
    def _delay_leading_z(commands, height=None):
        """Defer a leading Z move until after the first XY move, unless it goes up.

        FreeCAD emits the approach as "G0 Z5" then "G0 X.. Y..". After a tool
        change MillenniumOS has parked, so the machine sits high and over the
        toolsetter. Descending to clearance *before* traversing means the
        descent happens at the park position and the traverse then happens at
        clearance height -- straight through whatever is between, the toolsetter
        included.

        Reordering to XY first keeps the traverse at the (high, safe) park
        height and descends only once above the target. This is the legacy
        post's delayed_z / xy_seen behaviour, reset per operation.

        `height` is where the tool stands: a Z, PARKED, or None when unknown. A
        leading Z above it keeps FreeCAD's order, so an operation with a higher
        clearance than the last one crosses at its own height.

        FreeCAD 26.3 follows the "G0 Z5" of some operations (Adaptive with a helix
        entry, Facing) with one "G0 X.. Y.. Z5". When that rapid goes down it is
        split and its Z held too, or it would drop on a diagonal from over the
        toolsetter. Otherwise it stays whole: the tool may be lower than that Z.
        Any move still held at the end of the item is flushed rather than dropped.
        """
        result = []
        held = []
        xy_seen = False

        for command in commands:
            if command.Name not in MOVE_COMMANDS:
                result.append(command)
                continue

            params = command.Parameters
            has_xy = "X" in params or "Y" in params
            has_z = "Z" in params

            if not xy_seen:
                if has_xy:
                    xy_seen = True
                    down = has_z and height is not None and params["Z"] < height
                    if down and command.Name in RAPID_MOVES:
                        level = {k: v for k, v in params.items() if k != "Z"}
                        result.append(Path.Command(command.Name, level, command.Annotations))
                        held.append(
                            Path.Command(command.Name, {"Z": params["Z"]}, command.Annotations)
                        )
                    else:
                        result.append(command)
                elif has_z and height is not None and params["Z"] > height:
                    result.append(command)
                    height = params["Z"]
                elif has_z:
                    held.append(command)
                else:
                    result.append(command)
                continue

            # Flush before the next move, not immediately after the XY, so any
            # coolant-on between them still precedes the descent.
            if held:
                result.extend(held)
                held = []
            result.append(command)

        result.extend(held)
        return result

    def _expand_xy_before_z(self, postables):
        """Reorder each operation's approach so a Z descent follows the XY move.

        Runs in the expansion stage, before _optimize_duplicates_doubles(), so
        the axis-word deduplication that follows sees the final command order.

        In FreeCAD 26.3 the base implementation only decomposes a *combined* XYZ
        move into XY then Z, and only if it is the first move after a tool change.
        FreeCAD emits the approach as "G0 Z5" and then an XY or XYZ move, which that
        pass leaves untouched, so the deferral here is still needed. Later builds
        (FreeCAD #34783) handle both. It is also applied whether or not
        xy_before_z_after_tool_change is set: the base method is gated on that flag
        internally, this is not.

        The tool is parked high after a change to another tool, and after a rotary
        index whose Pre-Rotary Move retracts it. Elsewhere its height is the last Z.

        FreeCAD follows every WCS but the first with a move down to clearance height. That
        comes after the park and the probing, so before a tool change it would only take the
        old tool or the touch probe down there first, and it is dropped. Without a tool
        change it stays: the probe may stand lower than that.
        """
        super()._expand_xy_before_z(postables)

        for _, sublist in postables:
            height = None
            tool = None
            for index, item in enumerate(sublist):
                item_type = getattr(item, "item_type", None)
                if item_type == "tool_controller":
                    # A T for the loaded tool, to change its speed, moves nothing
                    number = item.data.get("tool_number")
                    if number is None or number != tool:
                        height = PARKED
                    tool = number
                elif item_type == "fixture":
                    commands = list(item.path.Commands)
                    if self._tool_change_next(sublist[index + 1:]):
                        kept = [c for c in commands if c.Name not in RAPID_MOVES]
                        if kept != commands:
                            item.path = Path.Path(kept)
                            commands = kept
                    height = self._height_after(commands, PARKED)
                    tool = None  # probing changes to the touch probe
                elif item_type == "rotation" and self.values.get("PRE_ROTARY_MOVE"):
                    height = PARKED

                if item_type != "operation":
                    continue
                if not item.path or not item.path.Commands:
                    continue
                commands = list(item.path.Commands)
                reordered = self._delay_leading_z(commands, height)
                height = self._height_after(commands, height)
                if reordered != commands:
                    item.path = Path.Path(reordered)

    def _reset_modal_state(self):
        """Force every tracked modal to re-emit on the next command.

        _convert_move() suppresses a parameter when machine_state.previous[p]
        equals it, and addCommand() repopulates `previous` from the live state
        before each conversion. So the only way to defeat the suppression is to
        null the live state; setting `previous` directly is overwritten.

        Nulls the attributes directly rather than calling setState(None) so
        this does not depend on that method existing. Logs loudly if it cannot
        reset -- a silent no-op here looks exactly like the feature working.
        """
        state = getattr(self, "machine_state", None)
        if state is None:
            Path.Log.error(
                "MillenniumOS: machine_state unavailable, cannot reset modals. "
                "Retracts may be suppressed as duplicates."
            )
            return

        tracked = getattr(state, "Tracked", None)
        if not tracked:
            Path.Log.error(
                "MillenniumOS: machine_state has no Tracked list, cannot reset modals."
            )
            return

        for key in tracked:
            try:
                setattr(state, key, None)
            except Exception as exc:  # noqa: BLE001 - diagnostic only
                Path.Log.error(f"MillenniumOS: could not null modal {key}: {exc}")

    def _convert_tool_change(self, command: Path.Command) -> str:
        """Emit a bare T word; MillenniumOS services the change in firmware.

        The legacy post suppressed M6 entirely and emitted T<n> on its own line.
        """
        tool = command.Parameters.get("T")
        if tool is None:
            return super()._convert_tool_change(command)

        # Reset modal state so the following M3 S... is not deduplicated away.
        self._reset_modal_state()
        return f"T{int(tool)}"

    def _convert_spindle_command(self, command: Path.Command) -> str:
        """Append the .9 wait suffix so RRF blocks until the spindle is at speed."""
        name = command.Name

        if name in SPINDLE_START:
            base = name.replace("M0", "M").rstrip()
            rpm = command.Parameters.get("S")
            suffixed = f"{base}{SPINDLE_WAIT_SUFFIX}"
            if rpm is not None:
                return f"{suffixed} S{int(rpm)}"
            return suffixed

        if name in SPINDLE_STOP:
            return f"M5{SPINDLE_WAIT_SUFFIX}"

        return super()._convert_spindle_command(command)

    def _convert_dwell(self, command: Path.Command) -> str:
        """Emit a dwell as G4 S, in seconds.

        FreeCAD's G4 P is in seconds, as in LinuxCNC. Translated G82 cycles and
        the toolhead_wait and coolant_delay pauses all use it. RRF reads G4 P as
        whole milliseconds, so "G4 P0.5" doesn't dwell at all. RRF rounds G4 S
        down to whole milliseconds, so 3 decimals is enough.
        """
        seconds = command.Parameters.get("P")
        if seconds is None:
            return super()._convert_dwell(command)

        value = f"{seconds:.3f}".rstrip("0").rstrip(".")
        return f"G4 S{value}"

    # ------------------------------------------------------------------
    # Inverse-time feed for continuous rotary moves
    # ------------------------------------------------------------------

    def convert_command_to_gcode(self, command: Path.Command) -> str:
        """Output each run of G1 moves that turn a rotary axis in G93, everything else in G94.

        Comments keep the feed mode. Any other command ends a G93 run: the post switches back
        to G94, and the next feed move restates its F, because RRF keeps no units-per-minute F
        through G93. Literal G-code items end a run too, see _convert_item_commands().
        """
        name = command.Name
        if name.startswith("("):
            return super().convert_command_to_gcode(command)

        self._check_rotary_limits(command)
        inverse = self._inverse_time_feed(command) if name in LINEAR_MOVES else None

        lines = []
        if inverse is not None:
            if not self._inverse_time:
                lines.append(FEED_INVERSE_TIME)
                self._inverse_time = True
            kept = {k: v for k, v in command.Parameters.items() if k != "F"}
            gcode = super().convert_command_to_gcode(Path.Command(name, kept)) or name
            lines.append(f"{gcode}{self.values.get('COMMAND_SPACE', ' ')}F{inverse}")
            return "\n".join(lines)

        lines.extend(self._leave_inverse_time())
        if self._restate_feed and name in FEED_MOVES:
            self._restate_feed = False
            gcode = self._convert_with_feed(command)
        else:
            gcode = super().convert_command_to_gcode(command)
        if not lines:
            return gcode
        return "\n".join(lines + ([gcode] if gcode else []))

    def _leave_inverse_time(self):
        """["G94"] when the output is in G93, and the next feed move then restates F."""
        if not self._inverse_time:
            return []
        self._inverse_time = False
        self._restate_feed = True
        return [FEED_UNITS_PER_MINUTE]

    def _convert_with_feed(self, command):
        """Convert a feed move with its F word, even when F did not change.

        The base drops an unchanged F (in _convert_move() against machine_state.previous on
        26.3rc1 and rc2), so `previous` loses F for the duration of the call.
        """
        state = getattr(self, "machine_state", None)
        feed = getattr(state, "F", None)
        if "F" in command.Parameters or feed is None:
            return super().convert_command_to_gcode(command)

        params = dict(command.Parameters)
        params["F"] = feed
        restated = Path.Command(command.Name, params, dict(command.Annotations))
        previous = getattr(state, "previous", None)
        if not isinstance(previous, dict):
            return super().convert_command_to_gcode(restated)
        saved = previous.get("F")
        previous["F"] = None
        try:
            return super().convert_command_to_gcode(restated)
        finally:
            previous["F"] = saved

    def _rotary_axis(self, letter):
        """The machine definition's rotary axis `letter`, or None."""
        axes = getattr(self._machine, "rotary_axes", None) or {}
        return axes.get(letter)

    def _check_rotary_limits(self, command):
        """Refuse a move to a rotary angle outside the machine definition's limits.

        RRF stops the job with "target position outside machine limits" at such a move, partway
        through the cut. A Rotary Surface spiral turns A once per Step Over, so a long part can
        reach the Spit Roast's ±3600° within one operation.
        """
        if command.Name not in MOVE_COMMANDS:
            return
        for letter in ROTARY_WORDS:
            value = command.Parameters.get(letter)
            axis = self._rotary_axis(letter) if value is not None else None
            if axis is None:
                continue
            low, high = float(axis.min_limit), float(axis.max_limit)
            if not low - ROTARY_LIMIT_TOLERANCE <= value <= high + ROTARY_LIMIT_TOLERANCE:
                raise ValueError(
                    f"{command.Name} {letter}{value:g} is outside the {letter} limits of the "
                    f"machine definition ({low:g} to {high:g}), and RRF would stop the job "
                    "there. Reduce how far the operation turns, for example with a larger "
                    "Step Over or by splitting it, or set the limits to match M208."
                )

    def _inverse_time_feed(self, command):
        """The G93 F word value for a G1 that turns a rotary axis, None for any other G1.

        Uses the tool tip's path over the part (rotary_tip_path()) and the move's F as the
        tool-tip feed. machine_state already holds this move's end, and `previous` its start.
        """
        state = getattr(self, "machine_state", None)
        previous = getattr(state, "previous", None)
        rotary = [w for w in ROTARY_WORDS if w in command.Parameters]
        if not rotary:
            return None
        if not isinstance(previous, dict):
            raise ValueError(
                "MillenniumOS: machine_state is unavailable, so the inverse-time feed of a rotary "
                "move can't be worked out."
            )
        turning = [w for w in rotary if previous.get(w) != getattr(state, w, None)]
        if not turning:
            return None
        if len(turning) > 1:
            raise ValueError(
                "MillenniumOS drives one rotary axis, but a G1 turns "
                f"{' and '.join(turning)} together."
            )

        letter = turning[0]
        axis = self._rotary_axis(letter)
        if axis is None:
            raise ValueError(
                f"A G1 turns {letter}, which is not a rotary axis of the machine definition."
            )
        wrap = getattr(axis, "wrap_strategy", "unwound")
        wrap = getattr(wrap, "value", wrap)
        if wrap != "unwound":
            raise ValueError(
                f"The {letter} axis wrap strategy is '{wrap}'. RRF turns {letter} the long way "
                "round when its angle wraps, so continuous rotary moves can't be posted. Set "
                "the wrap strategy to Unwound in the Machine Editor."
            )

        start = [previous.get(w) for w in LINEAR_WORDS + (letter,)]
        end = [getattr(state, w, None) for w in LINEAR_WORDS + (letter,)]
        if None in start or None in end:
            raise ValueError(
                f"A G1 turns {letter} from a position the post doesn't know, so its "
                "inverse-time feed can't be worked out. Move to a known X, Y, Z and "
                f"{letter} before the first rotary feed move."
            )
        feed = getattr(state, "F", None)
        if not feed:
            raise ValueError(f"A G1 that turns {letter} has no feed rate.")

        v = axis.rotation_vector
        length = rotary_tip_path(start[:3], end[:3], end[3] - start[3], (v.x, v.y, v.z))
        # machine_state holds FreeCAD's internal mm/s.
        return inverse_time_word(feed * 60.0, length)

    def _convert_start_section(self, section_name, sublist):
        """Each output file starts in G94 (the preamble)."""
        super()._convert_start_section(section_name, sublist)
        self._inverse_time = False
        self._restate_feed = False

    def _convert_item_commands(self, item, gcode_lines):
        """Leave inverse-time mode before literal G-code, such as a macro call."""
        if getattr(item, "item_type", None) == "str":
            gcode_lines.extend(self._leave_inverse_time())
        super()._convert_item_commands(item, gcode_lines)

    def _convert_rapid_move(self, command: Path.Command) -> str:
        """Drop F from G0. Rapids run at machine limits under MillenniumOS.

        The base class checks F_FOR_RAPID_MOVES inside the `elif` of the
        duplicate-parameter test, so with output.duplicates.parameters = false
        that branch never runs and "G0 Z5 F0" leaks through.
        """
        if "F" in command.Parameters:
            trimmed = {k: v for k, v in command.Parameters.items() if k != "F"}
            command = Path.Command(command.Name, trimmed)

        gcode = super()._convert_rapid_move(command)

        # Drop a rapid whose axis words were all removed as unchanged. The base
        # class has this guard for GCODE_MOVE_LINE/ARC/DWELL but not for rapids,
        # so a bare "G0" no-op leaks through.
        if isinstance(gcode, str) and len(gcode.split()) == 1:
            return None

        return gcode

    def _convert_arc_move(self, command: Path.Command) -> str:
        """Drop zero-valued I/J/K from arcs.

        The legacy post marked the arc offsets Control.NONZERO, so a zero
        offset was omitted entirely -- "G3 J-12.5 X-12.5 Y0" with no I. The
        base class emits every parameter present, producing a spurious K0 on
        every G17-plane arc.
        """
        zeros = [k for k in ("I", "J", "K") if command.Parameters.get(k) == 0]
        if zeros:
            kept = {k: v for k, v in command.Parameters.items() if k not in zeros}
            command = Path.Command(command.Name, kept)

        return super()._convert_arc_move(command)

    def _convert_modal_command(self, command: Path.Command) -> str:
        """Drop canned-cycle mode commands MillenniumOS does not implement.

        FreeCAD brackets each drill cycle with G98 (return to initial Z) and
        G80 (cancel cycle). RRF treats G83 as one-shot with an explicit R, so
        there is no modal state to set or cancel, and MillenniumOS lists G98
        and G99 as unsupported outright. Legacy output contains none of the
        three; without this the machine post emitted 84 of each on a
        drilling-heavy job.
        """
        if command.Name in UNSUPPORTED_MODAL:
            return None

        return super()._convert_modal_command(command)

    def _convert_coolant_command(self, command: Path.Command) -> str:
        """Prefix coolant M-codes with the legacy post's descriptive comment.

        FreeCAD 26.3 inserts bare M7/M8/M9 into the operation Path itself
        (Path/Op/Base.py, around the first and last GCODE_MOVE), so there is
        nothing to emit here -- only to label, matching legacy output:

            (Coolant on: Mist)
            M7
        """
        label = COOLANT_LABELS.get(command.Name)
        gcode = super()._convert_coolant_command(command)

        if label is None or not gcode:
            return gcode

        return f"({label})\n{gcode}"

    def _convert_fixture(self, command: Path.Command) -> str:
        """Park before a WCS change, then optionally probe and enable rotation comp."""
        offset = WCS_OFFSETS.get(command.Name)
        if offset is None:
            return super()._convert_fixture(command)

        lines: List[str] = []

        if self._active_wcs:
            lines.append("(Park ready for WCS change)")
            lines.append(GCODES.PARK)

        lines.append(f"(Switch to WCS {offset})")
        lines.append(command.Name)

        self._active_wcs = True

        if self.values.get("PROBE_MODE") == PROBE.ON_CHANGE:
            lines.append("(Probe origin in current WCS)")
            lines.append(GCODES.PROBE_OPERATOR)

        lines.append("(Enable rotation compensation if necessary)")
        lines.append(MCODES.ENABLE_ROTATION_COMPENSATION)

        # Modal state is meaningless across a park/probe cycle.
        self._reset_modal_state()

        return "\n".join(lines)

    # ------------------------------------------------------------------
    # Sanity checks
    # ------------------------------------------------------------------

    def get_sanity_checks(self, job):
        """Warn about configurations MillenniumOS cannot service safely.

        Squawks must be dicts in CAMSanity format, built with _create_squawk().
        Sanity.get_all_squawks() filters the returned list with s["squawkType"],
        so a plain string raises TypeError there -- and DlgPostProcess catches
        that exception and falls back to an empty list, which means one
        malformed squawk silently suppresses *every* warning for the job,
        upstream's included, and the dialog reports "No issues found".
        """
        issues = super().get_sanity_checks(job)

        operations = getattr(getattr(job, "Operations", None), "Group", None) or []
        active = [op for op in operations if getattr(op, "Active", True)]
        for op in active:
            message = rotary_feed_mode_problem(op)
            if message:
                issues.append(self._create_squawk("WARNING", message))
        if REVERSE_ROTARY_SURFACE and any(is_rotary_surface(op) for op in active):
            issues.append(
                self._create_squawk(
                    "NOTE",
                    translate(
                        "CAM",
                        "Rotary Surface: the post reverses the rotary angles so the "
                        "operation turns the same way as indexed operations (FreeCAD "
                        "issue 34792). If your FreeCAD build has that issue fixed, the "
                        "part will come out mirrored: update the post first.",
                    ),
                )
            )

        machine = self._machine
        if machine is None:
            return issues

        if machine.rotary_axes:
            # Compared by value rather than importing RotationStrategy, which only
            # exists on builds from 2026.10.01 onward.
            strategy = getattr(machine.kinematics, "rotation_strategy", None)
            if getattr(strategy, "value", "none") == "none":
                issues.append(
                    self._create_squawk(
                        "WARNING",
                        translate(
                            "CAM",
                            "The machine has rotary axes but declares no rotation "
                            "strategy, so an operation on a tilted work plane cannot "
                            "be posted. Set it to Post transform in the Machine Editor.",
                        ),
                    )
                )
            for letter, axis in sorted(machine.rotary_axes.items()):
                wrap = getattr(axis, "wrap_strategy", "unwound")
                wrap = getattr(wrap, "value", wrap)
                if wrap != "unwound":
                    issues.append(
                        self._create_squawk(
                            "WARNING",
                            translate(
                                "CAM",
                                "The {} axis wrap strategy is '{}'. RRF turns the axis the "
                                "long way round when its angle wraps, so continuous rotary "
                                "moves will not post. Set it to Unwound in the Machine Editor.",
                            ).format(letter, wrap),
                        )
                    )
            issues.append(
                self._create_squawk(
                    "NOTE",
                    translate(
                        "CAM",
                        "Work zero must sit on the rotary centreline: nothing applies a "
                        "pivot offset, and the inverse-time (G93) feeds of continuous "
                        "rotary moves are worked out from it.",
                    ),
                )
            )

        if len(machine.toolheads) > 1:
            issues.append(
                self._create_squawk(
                    "WARNING",
                    translate("CAM", "MillenniumOS supports a single spindle only."),
                )
            )

        if not self.values.get("VERSION_CHECK"):
            # NOTE rather than WARNING: this is an explicit opt-out and does not
            # make the G-code wrong, so it should not colour the tab red on
            # every post for someone who turned it off deliberately.
            issues.append(
                self._create_squawk(
                    "NOTE",
                    translate(
                        "CAM",
                        "Version checking is disabled. G-code may not match the "
                        "MillenniumOS version installed in firmware.",
                    ),
                )
            )

        return issues

    @property
    def tooltip(self):
        return """
        MillenniumOS post processor (machine flow).

        Targets RepRapFirmware running MillenniumOS. Tool changes, WCS probing
        and tool length setting are delegated to firmware macros. Requires a
        machine definition; output options are configured there rather than
        through command-line arguments.
        """

    @property
    def units(self):
        return self._units


# PostProcessorFactory.get_post_processor() resolves the class as
# postname.title(), where postname is the filename minus "_post.py".
# So "millennium_os_machine" -> "Millennium_Os_Machine". The name must match
# exactly or the factory raises AttributeError, silently falls back to
# WrapperPost, and fails with "The script does not have an 'export' function".
Millennium_Os_Machine = MillenniumOSMachine
