; G6501.1.g: BOSS - EXECUTE
;
; Probe the outside surface of a boss.
;
; J, K and L indicate the start X, Y and Z
; positions of the probe, which should be an
; approximate center of the boss, below the
; top surface.
; H indicates the approximate boss diameter,
; and is used to calculate a probing radius along
; with T, the clearance distance.
; If W is specified, the WCS origin will be set
; to the center of the boss.

; Make sure this file is not executed by the secondary motion system
if { !inputs[state.thisInput].active }
    M99

if { exists(param.W) && param.W != null && (param.W < 0 || param.W >= limits.workplaces) }
    abort { "Work Offset (W..) must be between 0 and " ^ limits.workplaces-1 ^ "!" }

if { !exists(param.J) || !exists(param.K) || !exists(param.L) }
    abort { "Must provide a start position to probe from using J, K and L parameters!" }

if { !exists(param.Z) }
    abort { "Must provide a probe position using the Z parameter!" }

if { !exists(param.H) }
    abort { "Must provide an approximate boss diameter using the H parameter!" }

; Default workOffset to the current workplace number if not specified
; with the W parameter.
var workOffset = { (exists(param.W) && param.W != null) ? param.W : move.workplaceNumber }


; WCS Numbers and Offsets are confusing. Work Offset indicates the offset
; from the first work co-ordinate system, so is 0-indexed. WCS number indicates
; the number of the work co-ordinate system, so is 1-indexed.
var wcsNumber = { var.workOffset + 1 }

; Increment the probe surface and point totals for status reporting
set global.mosPRST = { global.mosPRST + 1 }
set global.mosPRPT = { global.mosPRPT + 3 }

var pID = { global.mosFeatTouchProbe ? global.mosTPID : null }

; Make sure probe tool is selected
if { global.mosPTID != state.currentTool }
    abort { "Must run T" ^ global.mosPTID ^ " to select the probe tool before probing!" }

; Reset stored values that we're going to overwrite -
; center position, rotation and radius
M5010 W{var.workOffset} R37

; Store our own safe Z position as the current position. We return to
; this position where necessary to make moves across the workpiece to
; the next probe point.
; We do this _after_ any switch to the touch probe, because while the
; original position may have been safe with a different tool installed,
; the touch probe may be longer. After a tool change the spindle
; will be parked, so essentially our safeZ is at the parking location.
var safeZ = { param.L }

; Tool Radius is the first entry for each value in
; our extended tool table.

; Apply tool radius to clearance. We want to make sure
; the surface of the tool and the workpiece are the
; clearance distance apart, rather than less than that.
var clearance = { (exists(param.T) ? param.T : global.mosCL) + ((state.currentTool <= limits.tools-1 && state.currentTool >= 0) ? global.mosTT[state.currentTool][0] : 0) }

; Apply tool radius to overtravel. We want to allow
; less movement past the expected point of contact
; with the surface based on the tool radius.
; For big tools and low overtravel values, this value
; might end up being negative. This is fine, as long
; as the configured tool radius is accurate.
var overtravel = { (exists(param.O) ? param.O : global.mosOT) - ((state.currentTool <= limits.tools-1 && state.currentTool >= 0) ? global.mosTT[state.currentTool][0] : 0) }

; Commented due to memory limitations
; M7500 S{"Distance Modifiers adjusted for Tool Radius - Clearance=" ^ var.clearance ^ " Overtravel=" ^ var.overtravel }

; Boss Radius
var bR = { (param.H / 2) }

; J = start position X
; K = start position Y
; L = start position Z - our probe height

; Start position is operator chosen center of the boss
var sX = { param.J }
var sY = { param.K }


; Create an array of probe points for G6513
var numPoints = 3
var probePoints = { vector(var.numPoints, {{{null, null, null}, {null, null, null}},}) }

; Set first probe point directly (0 degrees) to avoid rounding errors
set var.probePoints[0][0][0] = {var.sX + var.bR + var.clearance, var.sY, param.Z}
set var.probePoints[0][0][1] = {var.sX + var.bR - var.overtravel, var.sY, param.Z}

; Generate remaining probe points
while { iterations < var.numPoints - 1 }
    var pointNo = { iterations + 1 }
    var probeAngle = { radians(120 * var.pointNo) }

    ; Set probe point directly with calculated positions
    ; We have to keep the lines short to avoid going over the 255 character limit
    ; So we should set each index separately
    set var.probePoints[var.pointNo][0][0] = { var.sX + (var.bR + var.clearance) * cos(var.probeAngle), var.sY + (var.bR + var.clearance) * sin(var.probeAngle), param.Z }
    set var.probePoints[var.pointNo][0][1] = { var.sX + (var.bR - var.overtravel) * cos(var.probeAngle), var.sY + (var.bR - var.overtravel) * sin(var.probeAngle), param.Z }

; Call G6513 to probe the points. C0 returns the touch positions
; without the tool radius and deflection applied, because G6513
; would apply them along our approach lines. Those only point at
; the wall of the boss if we started exactly on center.
G6513 I{var.pID} P{var.probePoints} S{var.safeZ} C0

; Extract the probed points from G6513's output
var result = { global.mosMI }
var pX = { vector(3, null) }
var pY = { vector(3, null) }

; Get the probed point from each surface
while { iterations < #var.result }
    set var.pX[iterations] = { var.result[iterations][0][0][0] }
    set var.pY[iterations] = { var.result[iterations][0][0][1] }

; Fit a circle to the points, with the tool radius and deflection
; applied along each radius. The wall is on the inside of each touch.
M98 P"mos/circle-fit.g" X{var.pX} Y{var.pY} S-1

var cX = { global.mosMI[0] }
var cY = { global.mosMI[1] }
var rad = { global.mosMI[2] }

; Update global vars for correct workplace
set global.mosWPCtrPos[var.workOffset]   = { var.cX, var.cY }
set global.mosWPRad[var.workOffset]      = { var.rad }

; Confirm we are at the safe Z height
G6550 I{var.pID} Z{var.safeZ}

; Move to the calculated center of the boss
G6550 I{var.pID} X{var.cX} Y{var.cY}

; Report probe results if requested
if { !exists(param.R) || param.R != 0 }
    M7601 W{var.workOffset}
    echo { "MillenniumOS: Setting WCS " ^ var.wcsNumber ^ " X,Y origin to the center of the boss." }

; Set WCS origin to the probed center
G10 L2 P{var.wcsNumber} X{var.cX} Y{var.cY}