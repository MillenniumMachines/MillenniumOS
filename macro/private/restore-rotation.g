; restore-rotation.g: RESTORE ROTATION COMPENSATION
;
; Re-applies the rotation compensation that M5011 applied
; (global.mosRot) after G27 or tool length probing cancelled it.
; Called by tpost.g and resume.g. Like M5011, this rotates
; around the origin of the active WCS, which tool changes and
; pauses do not change.

if { global.mosRot == null }
    M99

; Only restore during a job. A job that ends with an abort runs
; neither stop.g nor cancel.g, so mosRot can be left over from it.
; If another job starts first, start.g clears it.
if { job.file.fileName == null }
    set global.mosRot = null
    M99

; Leave it off for a tool change made while the job is paused,
; so that console jogs are not rotated. resume.g restores it.
if { state.status == "paused" }
    M99

G68 X0 Y0 R{global.mosRot}

echo { "MillenniumOS: Rotation compensation of " ^ global.mosRot ^ " degrees restored" }
