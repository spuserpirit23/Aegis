extends Node
class_name AegisGestureController

## Gestures on three independent layers, so they can overlap:
##   eyelids  BLINK                        (eyes scale)
##   gaze     LOOK_LEFT / LOOK_RIGHT       (eyes position, held)
##   head     HEAD_TILT_* (held), NOD / SHAKE_HEAD (one-shot)
## Held poses stay until IDLE or another pose on the same layer. One-shot head
## gestures return to the held head pose, not to centre.

const IDLE := "IDLE"
const BLINK := "BLINK"
const NOD := "NOD"
const HEAD_TILT_LEFT := "HEAD_TILT_LEFT"
const HEAD_TILT_RIGHT := "HEAD_TILT_RIGHT"
const LOOK_LEFT := "LOOK_LEFT"
const LOOK_RIGHT := "LOOK_RIGHT"
const LOOK_CENTER := "LOOK_CENTER"
const SHAKE_HEAD := "SHAKE_HEAD"
const GESTURES := [IDLE, BLINK, NOD, HEAD_TILT_LEFT, HEAD_TILT_RIGHT, LOOK_LEFT, LOOK_RIGHT, LOOK_CENTER, SHAKE_HEAD]

const TILT_DEGREES := 7.0
const LOOK_OFFSET := 8.0

@export_enum("IDLE", "BLINK", "NOD", "HEAD_TILT_LEFT", "HEAD_TILT_RIGHT", "LOOK_LEFT", "LOOK_RIGHT", "LOOK_CENTER", "SHAKE_HEAD") var gesture := IDLE

@onready var gesture_rig: Node2D = $"../GestureRig"
@onready var eyes: Node2D = $"../GestureRig/FaceRig/Eyes"

var _rig_base_position := Vector2.ZERO
var _rig_base_rotation := 0.0
var _eyes_base_position := Vector2.ZERO
var _eyes_base_scale := Vector2.ONE
var _held_rotation := 0.0
var _held_look := Vector2.ZERO
var _head_tween: Tween
var _gaze_tween: Tween
var _blink_tween: Tween
var _ready_to_apply := false


func _ready() -> void:
	_rig_base_position = gesture_rig.position
	_rig_base_rotation = gesture_rig.rotation
	_held_rotation = _rig_base_rotation
	_eyes_base_position = eyes.position
	_eyes_base_scale = eyes.scale
	_ready_to_apply = true


func set_gesture(new_gesture) -> bool:
	var normalized := String(new_gesture).strip_edges().to_upper()
	if not GESTURES.has(normalized):
		push_warning("Unknown Aegis gesture: %s" % normalized)
		return false
	gesture = normalized
	if _ready_to_apply:
		_play(normalized)
	return true


## Release every held pose and ease back to rest.
func stop_gesture() -> void:
	set_gesture(IDLE)


func is_blinking() -> bool:
	return _blink_tween != null and _blink_tween.is_valid() and _blink_tween.is_running()


func _play(next: String) -> void:
	match next:
		IDLE:
			_held_rotation = _rig_base_rotation
			_held_look = Vector2.ZERO
			_head_to(_held_rotation, 0.25)
			_gaze_to(_held_look, 0.2)
		BLINK:
			if is_blinking():
				return
			_blink_tween = create_tween()
			_blink_tween.tween_property(eyes, "scale", Vector2(_eyes_base_scale.x, 0.12), 0.07)
			_blink_tween.tween_property(eyes, "scale", _eyes_base_scale, 0.09)
		LOOK_LEFT:
			_held_look = Vector2(-LOOK_OFFSET, 0)
			_gaze_to(_held_look, 0.14)
		LOOK_RIGHT:
			_held_look = Vector2(LOOK_OFFSET, 0)
			_gaze_to(_held_look, 0.14)
		LOOK_CENTER:
			_held_look = Vector2.ZERO
			_gaze_to(_held_look, 0.14)
		HEAD_TILT_LEFT:
			_held_rotation = _rig_base_rotation + deg_to_rad(-TILT_DEGREES)
			_head_to(_held_rotation, 0.3)
		HEAD_TILT_RIGHT:
			_held_rotation = _rig_base_rotation + deg_to_rad(TILT_DEGREES)
			_head_to(_held_rotation, 0.3)
		NOD:
			_new_head_tween()
			_head_tween.tween_property(gesture_rig, "position", _rig_base_position + Vector2(0, 8), 0.12)
			_head_tween.parallel().tween_property(gesture_rig, "rotation", _held_rotation + deg_to_rad(2.5), 0.12)
			_head_tween.tween_property(gesture_rig, "position", _rig_base_position + Vector2(0, -3), 0.12)
			_head_tween.parallel().tween_property(gesture_rig, "rotation", _held_rotation - deg_to_rad(1.0), 0.12)
			_head_tween.tween_property(gesture_rig, "position", _rig_base_position, 0.14)
			_head_tween.parallel().tween_property(gesture_rig, "rotation", _held_rotation, 0.14)
		SHAKE_HEAD:
			_new_head_tween()
			_head_tween.tween_property(gesture_rig, "rotation", _held_rotation + deg_to_rad(-7.0), 0.09)
			_head_tween.tween_property(gesture_rig, "rotation", _held_rotation + deg_to_rad(7.0), 0.12)
			_head_tween.tween_property(gesture_rig, "rotation", _held_rotation + deg_to_rad(-4.0), 0.10)
			_head_tween.tween_property(gesture_rig, "rotation", _held_rotation, 0.12)


func _new_head_tween() -> void:
	if _head_tween != null and _head_tween.is_valid():
		_head_tween.kill()
	_head_tween = create_tween()


func _head_to(rotation: float, duration: float) -> void:
	_new_head_tween()
	_head_tween.set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_OUT)
	_head_tween.tween_property(gesture_rig, "rotation", rotation, duration)
	_head_tween.parallel().tween_property(gesture_rig, "position", _rig_base_position, duration)


func _gaze_to(offset: Vector2, duration: float) -> void:
	if _gaze_tween != null and _gaze_tween.is_valid():
		_gaze_tween.kill()
	_gaze_tween = create_tween()
	_gaze_tween.set_trans(Tween.TRANS_SINE).set_ease(Tween.EASE_OUT)
	_gaze_tween.tween_property(eyes, "position", _eyes_base_position + offset, duration)
