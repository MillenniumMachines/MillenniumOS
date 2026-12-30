; start.g - START NEW JOB

; Called by RRF when a job starts, before its first line.

; A job that ended with an abort ran neither stop.g nor cancel.g,
; so the rotation compensation it applied can be left over. Clear
; it, or the first tool change of this job would restore it.
; Rotation enabled outside of a job was meant for this one, so
; leave that alone.
if { exists(global.mosRotJob) && global.mosRotJob && global.mosRot != null }
    G69
    set global.mosRot = null
