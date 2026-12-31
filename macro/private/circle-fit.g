; circle-fit.g: FIT A CIRCLE TO 3 TOUCHES ON A BORE OR BOSS
;
; G6513 applies the tool radius and deflection along each approach
; line. G6500.1 and G6501.1 approach along lines through the start
; position, which only point at the wall when the start is exactly
; on center. From anywhere else the center and diameter came out
; wrong, by more the further off center the start was.
;
; The raw touches lie around the center of the feature wherever the
; probe started, so we:
;   - take the circumcenter of the raw touches,
;   - move each touch by the tool radius, less deflection, along its
;     radius from that center (outwards for a bore, inwards for a boss),
;   - and take the circumcenter again.
; The last two steps are run twice, because the first center is
; slightly off when the X and Y deflection differ.
;
; M98 P"mos/circle-fit.g" X{x1, x2, x3} Y{y1, y2, y3} S<1|-1>
;   X, Y: Touch positions from G6513 C0 (no compensation applied)
;   S:    1 for a bore, -1 for a boss
;
; Sets global.mosMI to { center X, center Y, radius }.

; Make sure this file is not executed by the secondary motion system
if { !inputs[state.thisInput].active }
    M99

if { !exists(param.X) || !exists(param.Y) || #param.X != 3 || #param.Y != 3 }
    abort { "circle-fit: Must provide 3 touch positions in X and Y!" }

if { !exists(param.S) || (param.S != 1 && param.S != -1) }
    abort { "circle-fit: S must be 1 (bore) or -1 (boss)!" }

; Tool radius less deflection in each axis, as G6513 calculates it.
var trX = { global.mosTT[state.currentTool][0] - global.mosTT[state.currentTool][1][0] }
var trY = { global.mosTT[state.currentTool][0] - global.mosTT[state.currentTool][1][1] }

; The points to fit: the raw touches first, then the compensated ones.
var qX = { vector(3, 0.0) }
var qY = { vector(3, 0.0) }
while { iterations < 3 }
    set var.qX[iterations] = { param.X[iterations] }
    set var.qY[iterations] = { param.Y[iterations] }

var cX = 0.0
var cY = 0.0

while { iterations < 3 }
    var pass = { iterations }

    ; Circumcenter of the 3 points, relative to the first one.
    var aX = { var.qX[1] - var.qX[0] }
    var aY = { var.qY[1] - var.qY[0] }
    var bX = { var.qX[2] - var.qX[0] }
    var bY = { var.qY[2] - var.qY[0] }
    var d = { 2 * (var.aX * var.bY - var.aY * var.bX) }

    ; The points are in a line, so there is no circle through them.
    if { abs(var.d) < 0.0000001 }
        abort { "Could not calculate center position from the probed points!" }

    var mA = { var.aX * var.aX + var.aY * var.aY }
    var mB = { var.bX * var.bX + var.bY * var.bY }
    set var.cX = { var.qX[0] + (var.bY * var.mA - var.aY * var.mB) / var.d }
    set var.cY = { var.qY[0] + (var.aX * var.mB - var.bX * var.mA) / var.d }

    ; Apply the compensation along each touch's radius from this center.
    if { var.pass < 2 }
        while { iterations < 3 }
            var nX = { param.X[iterations] - var.cX }
            var nY = { param.Y[iterations] - var.cY }
            var len = { sqrt(var.nX * var.nX + var.nY * var.nY) }
            if { var.len < 0.001 }
                abort { "Could not calculate center position from the probed points!" }
            var comp = { param.S * sqrt(pow(var.trX * var.nX, 2) + pow(var.trY * var.nY, 2)) / var.len }
            set var.qX[iterations] = { param.X[iterations] + var.comp * var.nX / var.len }
            set var.qY[iterations] = { param.Y[iterations] + var.comp * var.nY / var.len }

; All 3 compensated points are the same distance from the center.
var rad = { sqrt(pow(var.qX[0] - var.cX, 2) + pow(var.qY[0] - var.cY, 2)) }

if { exists(global.mosDebug) && global.mosDebug }
    echo { "circle-fit: center X=" ^ var.cX ^ " Y=" ^ var.cY ^ " radius=" ^ var.rad }

set global.mosMI = { var.cX, var.cY, var.rad }
