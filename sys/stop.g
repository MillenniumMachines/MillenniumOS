; stop.g - STOP CURRENT JOB

; Called on cancelling or finishing a job.
; Apparently also triggered when pausing.
; Park the spindle.
G27

; The job is over, so tool changes must not restore its
; rotation compensation.
set global.mosRot = null
