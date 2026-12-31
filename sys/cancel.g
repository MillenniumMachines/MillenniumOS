; Call M9 for Coolant Control
M9

; The job is cancelled, so tool changes must not restore its
; rotation compensation.
G69
set global.mosRot = null
