; G6503.1.g: RECTANGLE BLOCK - EXECUTE
;
; Probe the X and Y edges of a rectangular block.
; Calculate the dimensions of the block and set the
; WCS origin to the probed center of the block, if requested.

; Make sure this file is not executed by the secondary motion system
if { !inputs[state.thisInput].active }
    M99

if { exists(param.W) && param.W != null && (param.W < 0 || param.W >= limits.workplaces) }
    abort { "Work Offset (W..) must be between 0 and " ^ limits.workplaces-1 ^ "!" }

if { !exists(param.J) || !exists(param.K) || !exists(param.L) }
    abort { "Must provide a start position to probe from using J, K and L parameters!" }

if { !exists(param.Z) }
    abort { "Must provide a probe position using the Z parameter!" }

if { !exists(param.H) || !exists(param.I) }
    abort { "Must provide an approximate width and length using H and I parameters!" }

if { exists(param.T) && param.T != null && param.T <= 0 }
    abort { "Surface clearance distance must be greater than 0!" }

if { exists(param.C) && param.C != null && param.C <= 0 }
    abort { "Corner clearance distance must be greater than 0!" }

if { exists(param.O) && param.O != null && param.O <= 0 }
    abort { "Overtravel distance must be greater than 0!" }

; Default workOffset to the current workplace number if not specified
; with the W parameter.
var workOffset = { (exists(param.W) && param.W != null) ? param.W : move.workplaceNumber }

; WCS Numbers and Offsets are confusing. Work Offset indicates the offset
; from the first work co-ordinate system, so is 0-indexed. WCS number indicates
; the number of the work co-ordinate system, so is 1-indexed.
var wcsNumber = { var.workOffset + 1 }

; Increment the probe surface and point totals for status reporting
set global.mosPRST = { global.mosPRST + 4 }
set global.mosPRPT = { global.mosPRPT + 8 }

var pID = { global.mosFeatTouchProbe ? global.mosTPID : null }

; Make sure probe tool is selected
if { global.mosPTID != state.currentTool }
    abort { "Must run T" ^ global.mosPTID ^ " to select the probe tool before probing!" }

; Reset stored values that we're going to overwrite -
; center, dimensions and rotation
M5010 W{var.workOffset} R49

; Store our own safe Z position as the current position. We return to
; this position where necessary to make moves across the workpiece to
; the next probe point.
; We do this _after_ any switch to the touch probe, because while the
; original position may have been safe with a different tool installed,
; the touch probe may be longer. After a tool change the spindle
; will be parked, so essentially our safeZ is at the parking location.
var safeZ = { param.L }

; J = start position X
; K = start position Y
; L = start position Z
; Z = our probe height (absolute)
; H = approximate width of block in X
; I = approximate length of block in Y

; Approximate center of block
var sX   = { param.J }
var sY   = { param.K }

; Width and Height of block
var fW   = { param.H }
var fL   = { param.I }

; Half of width and height of block, used in
; lots of calculations so stored here.
var hW   = { var.fW/2 }
var hL   = { var.fL/2 }

; Tool Radius is the first entry for each value in
; our extended tool table.

; Apply tool radius to surface clearance. We want to
; make sure the surface of the tool and the workpiece
; are the clearance distance apart, rather than less
; than that.
var surfaceClearance = { ((!exists(param.T) || param.T == null) ? global.mosCL : param.T) + ((state.currentTool < #tools && state.currentTool >= 0) ? global.mosTT[state.currentTool][0] : 0) }

; Default corner clearance to the normal clearance
; distance, but allow it to be overridden if necessary.
var cornerClearance = { (!exists(param.C) || param.C == null) ? ((!exists(param.T) || param.T == null) ? global.mosCL : param.T) : param.C }

; Apply tool radius to overtravel. We want to allow
; less movement past the expected point of contact
; with the surface based on the tool radius.
; For big tools and low overtravel values, this value
; might end up being negative. This is fine, as long
; as the configured tool radius is accurate.
var overtravel = { (exists(param.O) ? param.O : global.mosOT) - ((state.currentTool < #tools && state.currentTool >= 0) ? global.mosTT[state.currentTool][0] : 0) }

; Check that 2 times the clearance distance isn't
; higher than the width or height of the block.
; Since we use the clearance distance to choose
; how far along each surface we should probe from
; the expected corners, a clearance higher than
; the width or height would mean we would try to
; probe off the edge of the block.
if { var.cornerClearance >= var.hW || var.cornerClearance >= var.hL }
    abort { "Corner clearance distance is more than half of the width or height of the block! Cannot probe." }

; The overtravel distance does not have the same
; requirement, as it is only used to adjust the
; probe target towards or away from the target
; surface rather.

; We can calculate the squareness of the block by probing inwards
; from each edge and calculating an angle.
; Our start position is then inwards by the clearance distance from
; both ends of the face.
; We need 8 probes to calculate the squareness of the block (2 for each edge).

; Quick mode not implemented yet
var pFull = { true }

; Calculate the probe positions for the surfaces
var points = { vector(2 - (var.pFull ? 0 : 1), {{null, null, param.Z}, {null, null, param.Z}}) }

var surface1 = { var.points }
var surface2 = { var.points }

; Surface 1, Point 1
set var.surface1[0][0][0] = { var.sX - var.hW - var.surfaceClearance }
set var.surface1[0][1][0] = { var.sX - var.hW + var.overtravel }
set var.surface1[0][0][1] = { var.sY - var.hL + var.cornerClearance }
set var.surface1[0][1][1] = { var.sY - var.hL + var.cornerClearance }

; Surface 1, Point 2
set var.surface1[1][0][0] = { var.sX - var.hW - var.surfaceClearance }
set var.surface1[1][1][0] = { var.sX - var.hW + var.overtravel }
set var.surface1[1][0][1] = { var.sY + var.hL - var.cornerClearance }
set var.surface1[1][1][1] = { var.sY + var.hL - var.cornerClearance }

; Surface 2, Point 1
set var.surface2[0][0][0] = { var.sX + var.hW + var.surfaceClearance }
set var.surface2[0][1][0] = { var.sX + var.hW - var.overtravel }
set var.surface2[0][0][1] = { var.sY + var.hL - var.cornerClearance }
set var.surface2[0][1][1] = { var.sY + var.hL - var.cornerClearance }

; Surface 2, Point 2
set var.surface2[1][0][0] = { var.sX + var.hW + var.surfaceClearance }
set var.surface2[1][1][0] = { var.sX + var.hW - var.overtravel }
set var.surface2[1][0][1] = { var.sY - var.hL + var.cornerClearance }
set var.surface2[1][1][1] = { var.sY - var.hL + var.cornerClearance }

; Probe the 2 X surfaces
; Retract between each surface but
; not between each point
G6513 I{var.pID} D1 H0 P{var.surface1, var.surface2} S{var.safeZ}

var pSfcX = { global.mosMI }

; Slope of each X surface: how far it moves in X per mm of Y.
; This is 0 for a surface that is square to the machine.
var kX1 = { (var.pSfcX[0][0][1][0] - var.pSfcX[0][0][0][0]) / (var.pSfcX[0][0][1][1] - var.pSfcX[0][0][0][1]) }
var kX2 = { (var.pSfcX[1][0][1][0] - var.pSfcX[1][0][0][0]) / (var.pSfcX[1][0][1][1] - var.pSfcX[1][0][0][1]) }
var kX = { (var.kX1 + var.kX2) / 2 }

; Angle between the 2 X surfaces, in degrees
var dXAngleDiff = { degrees(abs(atan(var.kX1) - atan(var.kX2))) }

; Make sure X surfaces are suitably parallel
if { var.dXAngleDiff > global.mosAngleTol }
    abort { "Rectangular block surfaces on X axis are not parallel (" ^ var.dXAngleDiff ^ " > " ^ global.mosAngleTol ^ ") - this block does not appear to be square." }

; Now we have validated that the block is square in X, we need to calculate
; the real center position of the block so we can probe the Y surfaces.

; Calculate left surface midpoint
var leftMidpoint = { (var.pSfcX[0][0][0][0] + var.pSfcX[0][0][1][0]) / 2 }

; Calculate right surface midpoint
var rightMidpoint = { (var.pSfcX[1][0][0][0] + var.pSfcX[1][0][1][0]) / 2 }

; Calculate the average of the left and right surface midpoints
set var.sX = { (var.leftMidpoint + var.rightMidpoint) / 2 }

; Use the recalculated center of the block to probe Y surfaces.

; Surface 1, Point 1
set var.surface1[0][0][0] = { var.sX + var.hW - var.cornerClearance }
set var.surface1[0][1][0] = { var.sX + var.hW - var.cornerClearance }
set var.surface1[0][0][1] = { var.sY - var.hL - var.surfaceClearance }
set var.surface1[0][1][1] = { var.sY - var.hL + var.overtravel }

; Surface 1, Point 2
set var.surface1[1][0][0] = { var.sX - var.hW + var.cornerClearance }
set var.surface1[1][1][0] = { var.sX - var.hW + var.cornerClearance }
set var.surface1[1][0][1] = { var.sY - var.hL - var.surfaceClearance }
set var.surface1[1][1][1] = { var.sY - var.hL + var.overtravel }

; Surface 2, Point 1
set var.surface2[0][0][0] = { var.sX - var.hW + var.cornerClearance }
set var.surface2[0][1][0] = { var.sX - var.hW + var.cornerClearance }
set var.surface2[0][0][1] = { var.sY + var.hL + var.surfaceClearance }
set var.surface2[0][1][1] = { var.sY + var.hL - var.overtravel }

; Surface 2, Point 2
set var.surface2[1][0][0] = { var.sX + var.hW - var.cornerClearance }
set var.surface2[1][1][0] = { var.sX + var.hW - var.cornerClearance }
set var.surface2[1][0][1] = { var.sY + var.hL + var.surfaceClearance }
set var.surface2[1][1][1] = { var.sY + var.hL - var.overtravel }

; Probe the 2 Y surfaces
G6513 I{var.pID} D1 H0 P{var.surface1, var.surface2} S{var.safeZ}

var pSfcY = { global.mosMI }

; Slope of each Y surface: how far it moves in Y per mm of X.
; This is 0 for a surface that is square to the machine.
var kY1 = { (var.pSfcY[0][0][1][1] - var.pSfcY[0][0][0][1]) / (var.pSfcY[0][0][1][0] - var.pSfcY[0][0][0][0]) }
var kY2 = { (var.pSfcY[1][0][1][1] - var.pSfcY[1][0][0][1]) / (var.pSfcY[1][0][1][0] - var.pSfcY[1][0][0][0]) }
var kY = { (var.kY1 + var.kY2) / 2 }

; Angle between the 2 Y surfaces, in degrees
var dYAngleDiff = { degrees(abs(atan(var.kY1) - atan(var.kY2))) }

; Make sure X surfaces are suitably parallel
if { var.dYAngleDiff > global.mosAngleTol }
    abort { "Rectangular block surfaces on Y axis are not parallel (" ^ var.dYAngleDiff ^ " > " ^ global.mosAngleTol ^ ") - this block does not appear to be square." }

; Okay, we have now validated that the block surfaces are square in both X and Y.
; But this does not mean they are square to each other, so we need to calculate
; the angle of one corner between 2 lines and check it meets our threshold.
; If one of the corners is square, then the other corners must also be square -
; because the probed surfaces are sufficiently parallel.

; Calculate the angle of the corner between X line 1 and Y line 1.
; This is the angle of the front-left corner of the block.
; The angles are between the line and their respective axis, so
; a perfect 90 degree corner with completely squared machine axes
; would report an error of 0 degrees.

var cornerAngleError = { abs(90 - degrees(abs(mod(var.pSfcX[0][2] - var.pSfcY[0][2], pi)))) }

; Make sure the corner angle is suitably perpendicular
if { var.cornerAngleError > global.mosAngleTol }
    abort { "Rectangular block corner angle is not perpendicular (" ^ var.cornerAngleError ^ " > " ^ global.mosAngleTol ^ ") - this block does not appear to be square." }

; We report the corner angle around 90 degrees
set global.mosWPCnrDeg[var.workOffset] = { 90 + var.cornerAngleError }

; Abort if the corner angle is greater than a certain threshold.
if { (var.cornerAngleError > global.mosAngleTol) }
    abort { "Rectangular block corner angle is not perpendicular (" ^ var.cornerAngleError ^ " > " ^ global.mosAngleTol ^ ") - this block does not appear to be square." }

; Calculate bottom surface midpoint
var bottomMidpoint = { (var.pSfcY[0][0][0][1] + var.pSfcY[0][0][1][1]) / 2 }

; Calculate top surface midpoint
var topMidpoint = { (var.pSfcY[1][0][0][1] + var.pSfcY[1][0][1][1]) / 2 }

; Calculate center Y as midpoint between bottom and top surfaces
set var.sY = { (var.bottomMidpoint + var.topMidpoint) / 2 }

; The X surfaces were probed around the start position in Y, which is
; not exactly the middle of the block. If the block is rotated, var.sX is
; only right at that height in Y. So treat each pair of surfaces as a
; centre line, and find where the 2 lines cross:
;   between the X surfaces: x = mXx + kX * (y - mXy)
;   between the Y surfaces: y = mYy + kY * (x - mYx)
var mXx = { var.sX }
var mXy = { (var.pSfcX[0][0][0][1] + var.pSfcX[0][0][1][1] + var.pSfcX[1][0][0][1] + var.pSfcX[1][0][1][1]) / 4 }
var mYx = { (var.pSfcY[0][0][0][0] + var.pSfcY[0][0][1][0] + var.pSfcY[1][0][0][0] + var.pSfcY[1][0][1][0]) / 4 }
var mYy = { var.sY }

; Distance in Y from the middle of the X touches to the centre
var dY = { ((var.mYy - var.mXy) + var.kY * (var.mXx - var.mYx)) / (1 - var.kX * var.kY) }
set var.sX = { var.mXx + var.kX * var.dY }
set var.sY = { var.mXy + var.dY }

; Set the centre of the block
set global.mosWPCtrPos[var.workOffset] = { var.sX, var.sY }

; We can now calculate the actual dimensions of the block.
; The dimensions are the difference between the average of each
; pair of points of each line.
set global.mosWPDims[var.workOffset][0] = { abs(((var.pSfcX[0][0][0][0] + var.pSfcX[0][0][1][0]) / 2) - ((var.pSfcX[1][0][0][0] + var.pSfcX[1][0][1][0]) / 2)) }
set global.mosWPDims[var.workOffset][1] = { abs(((var.pSfcY[0][0][0][1] + var.pSfcY[0][0][1][1]) / 2) - ((var.pSfcY[1][0][0][1] + var.pSfcY[1][0][1][1]) / 2)) }

; Set the global error in dimensions
; This can be used by other macros to configure the touch probe deflection.
set global.mosWPDimsErr[var.workOffset] = { abs(var.fW - global.mosWPDims[var.workOffset][0]), abs(var.fL - global.mosWPDims[var.workOffset][1]) }

; Make sure we're at the safeZ height
G6550 I{var.pID} Z{var.safeZ}

; Move to the calculated center of the block
G6550 I{var.pID} X{var.sX} Y{var.sY}

; Calculate the rotation of the block against the X axis.
; After the checks above, we know the block is rectangular,
; within our threshold for squareness, but it might still be
; rotated in relation to our axes. We use the average of the 2
; longest surfaces, because a touch error changes the angle less
; when the touches are further apart.
; We need to normalise the rotation to be within +- 45 degrees

var aR = { (var.fW > var.fL) ? atan(var.kY) : -atan(var.kX) }

; Reduce the angle to below +/- 45 degrees (pi/4 radians)
while { var.aR > pi/4 || var.aR < -pi/4 }
    if { var.aR > pi/4 }
        set var.aR = { var.aR - pi/2 }
    elif { var.aR < -pi/4 }
        set var.aR = { var.aR + pi/2 }

set global.mosWPDeg[var.workOffset] = { degrees(var.aR) }

; Report probe results if requested
if { !exists(param.R) || param.R != 0 }
    M7601 W{var.workOffset}
    echo { "MillenniumOS: Setting WCS " ^ var.wcsNumber ^ " X,Y origin to the center of the rectangle block." }

; Set WCS origin to the probed center
G10 L2 P{var.wcsNumber} X{var.sX} Y{var.sY}