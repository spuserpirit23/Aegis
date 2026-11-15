extends Node
class_name AegisExpressionController

## Poses the eyes, brows, mouth and glow for an emotion at a given intensity.
## Changes ease in over a few frames instead of snapping. The mouth is owned
## by the SpeakingController, which layers lip movement on the emotional shape
## this controller hands it.

const NEUTRAL := "NEUTRAL"
const HAPPY := "HAPPY"
const SAD := "SAD"
const ANGRY := "ANGRY"
const SURPRISED := "SURPRISED"
const THINKING := "THINKING"
const CONFUSED := "CONFUSED"
const CONCERNED := "CONCERNED"
const EXPRESSIONS := [NEUTRAL, HAPPY, SAD, ANGRY, SURPRISED, THINKING, CONFUSED, CONCERNED]

## How quickly the face eases toward a new pose (higher is faster).
const EASE_SPEED := 9.0

@export_enum("NEUTRAL", "HAPPY", "SAD", "ANGRY", "SURPRISED", "THINKING", "CONFUSED", "CONCERNED") var emotion := NEUTRAL
@export_range(0.0, 1.0, 0.01) var intensity := 1.0

@onready var left_eye: Polygon2D = $"../GestureRig/FaceRig/Eyes/LeftEye"
@onready var right_eye: Polygon2D = $"../GestureRig/FaceRig/Eyes/RightEye"
@onready var left_brow: Line2D = $"../GestureRig/FaceRig/Eyebrows/LeftEyebrow"
@onready var right_brow: Line2D = $"../GestureRig/FaceRig/Eyebrows/RightEyebrow"
@onready var mouth_line: Line2D = $"../GestureRig/FaceRig/Mouth/MouthLine"
@onready var emotion_glow: Polygon2D = $"../GestureRig/FaceRig/FacialEffects/EmotionGlow"
@onready var speaking_controller: Node = $"../SpeakingController"

## Flat [x0, y0, x1, y1, ...] -> PackedVector2Array. (Passing plain numbers to
## PackedVector2Array() silently yields zero vectors, which collapsed the
## brows and mouth to a point.)
static func _v(flat: Array) -> PackedVector2Array:
	var points := PackedVector2Array()
	for i in range(0, flat.size() - 1, 2):
		points.append(Vector2(flat[i], flat[i + 1]))
	return points

var _NEUTRAL_LEFT_BROW := _v([-20, 0, 18, -6])
var _NEUTRAL_RIGHT_BROW := _v([-18, -6, 20, 0])
var _NEUTRAL_MOUTH := _v([-18, 0, 0, 6, 18, 0])
const _NEUTRAL_GLOW := Color(0.35, 0.78, 1.0, 0.08)

var _ready_to_apply := false
var _left_eye_base_position := Vector2.ZERO
var _right_eye_base_position := Vector2.ZERO
var _left_brow_base_position := Vector2.ZERO
var _right_brow_base_position := Vector2.ZERO
var _mouth_base_position := Vector2.ZERO
var _eye_base_scale := Vector2.ONE

var _target := {}   # pose the face is easing toward
var _current := {}  # pose currently drawn


func _ready() -> void:
	_left_eye_base_position = left_eye.position
	_right_eye_base_position = right_eye.position
	_left_brow_base_position = left_brow.position
	_right_brow_base_position = right_brow.position
	_mouth_base_position = mouth_line.position
	_eye_base_scale = left_eye.scale
	_ready_to_apply = true
	_target = _resolve_pose(emotion, intensity)
	_current = _target.duplicate(true)
	_draw(_current)


func _process(delta: float) -> void:
	if not _ready_to_apply or _current.is_empty():
		return
	var weight := 1.0 - exp(-EASE_SPEED * delta)
	for key in _target:
		var to = _target[key]
		var from = _current[key]
		if to is PackedVector2Array:
			_current[key] = _blend_points(from, to, weight)
		else:
			_current[key] = from.lerp(to, weight)
	_draw(_current)


func set_emotion(new_emotion) -> bool:
	var normalized := String(new_emotion).strip_edges().to_upper()
	if not EXPRESSIONS.has(normalized):
		push_warning("Unknown Aegis expression: %s" % normalized)
		return false
	if normalized != emotion:
		emotion = normalized
		_retarget()
	return true


func set_intensity(value) -> void:
	var clamped := clampf(float(value), 0.0, 1.0)
	if not is_equal_approx(clamped, intensity):
		intensity = clamped
		_retarget()


## Jump straight to the target pose (no easing), e.g. on first show.
func snap() -> void:
	if _ready_to_apply:
		_current = _target.duplicate(true)
		_draw(_current)


func _retarget() -> void:
	if _ready_to_apply:
		_target = _resolve_pose(emotion, intensity)


func _resolve_pose(expression: String, t: float) -> Dictionary:
	var pose := _pose_for(expression)
	return {
		"left_eye_position": _left_eye_base_position.lerp(_left_eye_base_position + pose.left_eye_offset, t),
		"right_eye_position": _right_eye_base_position.lerp(_right_eye_base_position + pose.right_eye_offset, t),
		"eye_scale": _eye_base_scale.lerp(pose.eye_scale, t),
		"left_brow_position": _left_brow_base_position.lerp(_left_brow_base_position + pose.left_brow_offset, t),
		"right_brow_position": _right_brow_base_position.lerp(_right_brow_base_position + pose.right_brow_offset, t),
		"mouth_position": _mouth_base_position.lerp(_mouth_base_position + pose.mouth_offset, t),
		"left_brow_points": _blend_points(_NEUTRAL_LEFT_BROW, pose.left_brow_points, t),
		"right_brow_points": _blend_points(_NEUTRAL_RIGHT_BROW, pose.right_brow_points, t),
		"mouth_points": _blend_points(_NEUTRAL_MOUTH, pose.mouth_points, t),
		"glow_color": _NEUTRAL_GLOW.lerp(pose.glow_color, t),
	}


func _draw(p: Dictionary) -> void:
	left_eye.position = p.left_eye_position
	right_eye.position = p.right_eye_position
	left_eye.scale = p.eye_scale
	right_eye.scale = p.eye_scale
	left_brow.position = p.left_brow_position
	right_brow.position = p.right_brow_position
	mouth_line.position = p.mouth_position
	left_brow.points = p.left_brow_points
	right_brow.points = p.right_brow_points
	emotion_glow.color = p.glow_color
	if speaking_controller != null and speaking_controller.has_method("set_emotional_mouth_shape"):
		speaking_controller.set_emotional_mouth_shape(p.mouth_points)
	else:
		mouth_line.points = p.mouth_points


func _blend_points(from_points: PackedVector2Array, to_points: PackedVector2Array, weight: float) -> PackedVector2Array:
	var result := PackedVector2Array()
	for index in from_points.size():
		result.append(from_points[index].lerp(to_points[index], weight))
	return result


func _pose_for(expression: String) -> Dictionary:
	match expression:
		HAPPY:
			return _pose(Vector2.ONE, Vector2.ZERO, Vector2.ZERO, Vector2(0, -4), Vector2(0, -4), Vector2(0, 0), _v([-20, -4, 18, -8]), _v([-18, -8, 20, -4]), _v([-22, 0, 0, 14, 22, 0]), Color(1.0, 0.82, 0.24, 0.18))
		SAD:
			return _pose(Vector2(1.0, 0.82), Vector2(0, 4), Vector2(0, 4), Vector2(0, 6), Vector2(0, 6), Vector2(0, 4), _v([-20, -6, 18, 2]), _v([-18, 2, 20, -6]), _v([-20, 8, 0, 0, 20, 8]), Color(0.27, 0.45, 1.0, 0.16))
		ANGRY:
			return _pose(Vector2(1.0, 0.72), Vector2.ZERO, Vector2.ZERO, Vector2(0, 3), Vector2(0, 3), Vector2(0, 1), _v([-20, -8, 18, 2]), _v([-18, 2, 20, -8]), _v([-18, 4, 0, 0, 18, 4]), Color(1.0, 0.19, 0.12, 0.18))
		SURPRISED:
			return _pose(Vector2(1.12, 1.32), Vector2(0, -2), Vector2(0, -2), Vector2(0, -10), Vector2(0, -10), Vector2(0, 2), _v([-20, -6, 18, -6]), _v([-18, -6, 20, -6]), _v([-10, 0, 0, 18, 10, 0]), Color(0.55, 0.9, 1.0, 0.2))
		THINKING:
			return _pose(Vector2(0.92, 0.88), Vector2(-2, 1), Vector2(-2, 1), Vector2(-2, -2), Vector2(-2, 5), Vector2(3, 1), _v([-20, -2, 18, -9]), _v([-18, 0, 20, 2]), _v([-16, 2, 0, 5, 16, 1]), Color(0.65, 0.42, 1.0, 0.17))
		CONFUSED:
			return _pose(Vector2(0.95, 0.9), Vector2(-1, 2), Vector2(1, -1), Vector2(0, -8), Vector2(0, 5), Vector2(0, 2), _v([-20, -8, 18, -2]), _v([-18, 4, 20, -6]), _v([-18, 1, 0, 7, 18, 2]), Color(0.42, 1.0, 0.78, 0.15))
		CONCERNED:
			# Inner brow ends raised, eyes slightly softened, a small flat-to-down
			# mouth: attentive and steady, not distressed.
			return _pose(Vector2(1.0, 0.92), Vector2(0, 1), Vector2(0, 1), Vector2(0, -2), Vector2(0, -2), Vector2(0, 2), _v([-20, 2, 18, -8]), _v([-18, -8, 20, 2]), _v([-16, 3, 0, 1, 16, 3]), Color(0.95, 0.55, 0.75, 0.15))
		_:
			return _pose(Vector2.ONE, Vector2.ZERO, Vector2.ZERO, Vector2.ZERO, Vector2.ZERO, Vector2.ZERO, _NEUTRAL_LEFT_BROW, _NEUTRAL_RIGHT_BROW, _NEUTRAL_MOUTH, _NEUTRAL_GLOW)


func _pose(
	eye_scale: Vector2,
	left_eye_offset: Vector2,
	right_eye_offset: Vector2,
	left_brow_offset: Vector2,
	right_brow_offset: Vector2,
	mouth_offset: Vector2,
	left_brow_points: PackedVector2Array,
	right_brow_points: PackedVector2Array,
	mouth_points: PackedVector2Array,
	glow_color: Color
) -> Dictionary:
	return {
		"eye_scale": eye_scale,
		"left_eye_offset": left_eye_offset,
		"right_eye_offset": right_eye_offset,
		"left_brow_offset": left_brow_offset,
		"right_brow_offset": right_brow_offset,
		"mouth_offset": mouth_offset,
		"left_brow_points": left_brow_points,
		"right_brow_points": right_brow_points,
		"mouth_points": mouth_points,
		"glow_color": glow_color,
	}
