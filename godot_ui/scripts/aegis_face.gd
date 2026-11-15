extends Node2D
class_name AegisFace

## Animated face. apply_bridge_state() turns a /state payload into expression,
## speech and gestures:
##   expression + intensity  <- state.face (brain/face.py, from the emotion engine)
##   mouth movement          <- status == "speaking"
##   nod                     <- a reply starts being spoken
##   head tilt (held)        <- listening to the microphone, or waiting on a yes/no
##   blinks                  <- idle timer, plus one on each expression change
##
## With `standalone` on (running AegisFace.tscn by itself) the face polls the
## bridge and shows a minimal chat panel. Embedded in the main UI it is off,
## and AegisMainUI feeds it state instead.

const BRIDGE_URL := "http://127.0.0.1:8765"
const POLL_SECONDS := 0.35
const BLINK_MIN_S := 2.5
const BLINK_MAX_S := 6.0

@export var standalone := true
@export_enum("NEUTRAL", "HAPPY", "SAD", "ANGRY", "SURPRISED", "THINKING", "CONFUSED", "CONCERNED") var emotion := "NEUTRAL"
@export_range(0.0, 1.0, 0.01) var emotion_intensity := 0.0
@export var gesture := "IDLE"
@export var speaking := false
@export_multiline var remark := ""

@onready var animation_player: AnimationPlayer = $AnimationPlayer
@onready var expression_controller: Node = $ExpressionController
@onready var gesture_controller: Node = $GestureController
@onready var speaking_controller: Node = $SpeakingController

var _rng := RandomNumberGenerator.new()
var _blink_timer := 3.0
var _last_status := ""
var _held_gesture := "IDLE"

# Standalone mode only.
var _http: HTTPRequest
var _poll_elapsed := 0.0
var _input: LineEdit
var _reply_label: Label
var _status_label: Label
var _bridge_token := ""


func _ready() -> void:
	_rng.randomize()
	_blink_timer = _rng.randf_range(BLINK_MIN_S, BLINK_MAX_S)
	if animation_player.has_animation("idle"):
		animation_player.play("idle")
	if standalone:
		_load_bridge_token()
		_http = HTTPRequest.new()
		add_child(_http)
		_http.request_completed.connect(_on_http_completed)
		_build_interface()
		_poll_state()
		_center_in_viewport()
		get_viewport().size_changed.connect(_center_in_viewport)


func _process(delta: float) -> void:
	_blink_timer -= delta
	if _blink_timer <= 0.0:
		_blink_timer = _rng.randf_range(BLINK_MIN_S, BLINK_MAX_S)
		set_gesture("BLINK")
	if standalone:
		_poll_elapsed += delta
		if _poll_elapsed >= POLL_SECONDS and _http.get_http_client_status() == HTTPClient.STATUS_DISCONNECTED:
			_poll_elapsed = 0.0
			_poll_state()


# ═══════════════════════════════════════════════════
#  STATE → FACE
# ═══════════════════════════════════════════════════

## Drive the face from a bridge /state payload. `listening_hint` lets the UI
## show attention the moment the mic button is pressed, before the bridge
## confirms capture.
func apply_bridge_state(state: Dictionary, listening_hint := false) -> void:
	var face = state.get("face", {})
	if typeof(face) != TYPE_DICTIONARY:
		face = {}
	var status := str(state.get("status", "ready"))
	var expression := str(face.get("expression", "NEUTRAL"))
	if expression != emotion:
		set_gesture("BLINK")
	set_emotion(expression)
	set_intensity(float(face.get("intensity", 0.0)))

	if status == "speaking":
		start_speaking()
		if _last_status != "speaking" and expression != "CONCERNED":
			set_gesture("NOD")
	else:
		stop_speaking()
	_last_status = status

	var hold := "IDLE"
	if listening_hint or bool(state.get("is_listening", false)) or status in ["listening", "transcribing"]:
		hold = "HEAD_TILT_LEFT"   # attending to the speaker
	elif state.get("pending_action") != null or state.get("pending_name") != null:
		hold = "HEAD_TILT_RIGHT"  # asked a yes/no question, waiting
	if hold != _held_gesture:
		_held_gesture = hold
		set_gesture(hold)


## Bridge unreachable: rest the face instead of freezing mid-expression.
func apply_offline() -> void:
	set_emotion("NEUTRAL")
	set_intensity(0.0)
	stop_speaking()
	_last_status = ""
	if _held_gesture != "IDLE":
		_held_gesture = "IDLE"
		set_gesture("IDLE")


func set_emotion(new_emotion) -> bool:
	var changed: bool = expression_controller.set_emotion(new_emotion)
	if changed:
		emotion = expression_controller.emotion
	return changed


func set_intensity(value) -> void:
	expression_controller.set_intensity(value)
	emotion_intensity = expression_controller.intensity


func set_gesture(new_gesture) -> bool:
	var changed: bool = gesture_controller.set_gesture(new_gesture)
	if changed:
		gesture = gesture_controller.gesture
	return changed


func start_speaking() -> void:
	speaking_controller.start_speaking()
	speaking = true


func stop_speaking() -> void:
	speaking_controller.stop_speaking()
	speaking = false


func apply_face_state(
	new_emotion: String,
	new_intensity: float,
	new_gesture: String,
	is_speaking: bool,
	new_remark: String
) -> void:
	set_emotion(new_emotion)
	set_intensity(new_intensity)
	set_gesture(new_gesture)
	if is_speaking:
		start_speaking()
	else:
		stop_speaking()
	remark = new_remark


# ═══════════════════════════════════════════════════
#  STANDALONE MODE (AegisFace.tscn run by itself)
# ═══════════════════════════════════════════════════

func _load_bridge_token() -> void:
	_bridge_token = OS.get_environment("AEGIS_BRIDGE_TOKEN").strip_edges()
	if _bridge_token.is_empty():
		var token_path := ProjectSettings.globalize_path("res://").path_join("../.aegis/bridge_token")
		if FileAccess.file_exists(token_path):
			var f := FileAccess.open(token_path, FileAccess.READ)
			if f:
				_bridge_token = f.get_as_text().strip_edges()


func _bridge_headers(json_body: bool = false) -> PackedStringArray:
	var headers := PackedStringArray()
	if not _bridge_token.is_empty():
		headers.append("Authorization: Bearer " + _bridge_token)
	if json_body:
		headers.append("Content-Type: application/json")
	return headers


func _poll_state() -> void:
	_http.request(BRIDGE_URL + "/state", _bridge_headers(), HTTPClient.METHOD_GET)


func _send_message() -> void:
	var text := _input.text.strip_edges()
	if text.is_empty() or _http.get_http_client_status() != HTTPClient.STATUS_DISCONNECTED:
		return
	_input.clear()
	_status_label.text = "Aegis is thinking..."
	var body := JSON.stringify({"text": text})
	_http.request(BRIDGE_URL + "/respond", _bridge_headers(true), HTTPClient.METHOD_POST, body)


func _on_input_submitted(_text: String) -> void:
	_send_message()


func _on_http_completed(_result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	if response_code == 401:
		_load_bridge_token()
		_status_label.text = "Bridge auth failed (token)"
		apply_offline()
		return
	if response_code != 200:
		_status_label.text = "Bridge offline: start Aegis with run_ui.bat"
		apply_offline()
		return
	var parsed = JSON.parse_string(body.get_string_from_utf8())
	if typeof(parsed) != TYPE_DICTIONARY or not parsed.has("status"):
		return
	apply_bridge_state(parsed)
	_reply_label.text = str(parsed.get("reply", ""))
	_status_label.text = "%s  |  %s (%.2f)  |  Trust: %s" % [
		str(parsed.status).capitalize(), emotion, emotion_intensity, str(parsed.get("trust", "?"))]


func _build_interface() -> void:
	var layer := CanvasLayer.new()
	add_child(layer)
	var panel := PanelContainer.new()
	panel.position = Vector2(24, 24)
	panel.size = Vector2(360, 150)
	layer.add_child(panel)
	var box := VBoxContainer.new()
	box.add_theme_constant_override("separation", 8)
	panel.add_child(box)
	_reply_label = Label.new()
	_reply_label.text = "Connecting to Aegis..."
	_reply_label.autowrap_mode = TextServer.AUTOWRAP_WORD_SMART
	_reply_label.custom_minimum_size = Vector2(330, 76)
	box.add_child(_reply_label)
	_status_label = Label.new()
	_status_label.text = "Starting..."
	box.add_child(_status_label)
	var row := HBoxContainer.new()
	box.add_child(row)
	_input = LineEdit.new()
	_input.placeholder_text = "Talk to Aegis"
	_input.size_flags_horizontal = Control.SIZE_EXPAND_FILL
	_input.text_submitted.connect(_on_input_submitted)
	row.add_child(_input)
	var button := Button.new()
	button.text = "Send"
	button.pressed.connect(_send_message)
	row.add_child(button)


func _center_in_viewport() -> void:
	var viewport_size = get_viewport().get_visible_rect().size
	position = viewport_size / 2
