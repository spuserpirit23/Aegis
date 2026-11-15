extends Control
class_name AegisMainUI

## Main dashboard. Every indicator here is driven by something the bridge
## measured (see aegis_bridge.py: state(), health(), listen_state()); when the
## bridge is unreachable the indicators say so instead of keeping old values.

const BRIDGE_URL := "http://127.0.0.1:8765"
const POLL_INTERVAL := 0.35
const MODULE_POLL_INTERVAL := 0.6
const LISTEN_POLL_INTERVAL := 0.12   # fast enough for a responsive input meter
const MODULE_STALE_AFTER_S := 2.5
const WAVE_BAR_COUNT := 16

const GREEN := "#4ade80"
const AMBER := "#fbbf24"
const RED := "#f87171"
const MUTED := "#94a3b8"

# Bridge state (last successful /state)
var current_plugin := "CONVERSATION"
var status := "offline"
var emotion_tendency := "neutral"
var face_expression := "NEUTRAL"
var engine_intensity := 0.0
var trust_score := 0
var trust_level_str := "LOW"
var active_user := "Guest"
var reply_text := ""
var _bridge_online := false
var _bridge_latency_ms := -1
var _health: Dictionary = {}
var _model: Dictionary = {}

# Voice input state
var is_listening := false        # capture requested or running
var _listen_phase := "idle"      # idle | starting | listening | transcribing
var _input_level := 0.0          # measured mic level (0..1), smoothed
var _input_level_target := 0.0
var _speech_detected := false
var _listen_elapsed := 0.0
var _listen_timeout := 6.0
var _cancel_requested := false   # cancel to send once the listen client is free
var _pending_voice_request := ""
var _listen_poll_timer := 0.0

# Timers / animation
var _time := 0.0
var _poll_timer := 0.0
var _poll_sent_ms := 0
var _module_poll_timer := 0.0
var _module_last_ok_ms := 0
var _module_last_failed := false
var _wave_bars_left: Array[ColorRect] = []
var _wave_bars_right: Array[ColorRect] = []

# HTTP clients — one per concern so a slow request never blocks another
var _http: HTTPRequest          # /state polling
var _http_listen: HTTPRequest   # /listen, /listen_status, /listen_cancel
var _http_post: HTTPRequest     # /respond, /voice_respond
var _http_module: HTTPRequest   # plugin overlay data
var _post_queue: Array = []     # [path, payload] waiting for _http_post

# Bridge authentication (per-launch bearer token; see brain/bridge_auth.py)
var _bridge_token := ""

# Live speech typewriter state
var _is_typewriting := false
var _typewriter_text := ""
var _typewriter_index := 0
var _typewriter_timer := 0.0
var _typewriter_pending_send := false

# Nodes
@onready var face: AegisFace = $CenterContainer/AvatarAnchor/Face
@onready var captions_panel: PanelContainer = $CaptionsPanel
@onready var captions_label: Label = $CaptionsPanel/VBox/CaptionsText
@onready var input_line_edit: LineEdit = $CaptionsPanel/VBox/InputRow/InputContainer/HBox/LineEdit
@onready var send_btn: Button = $CaptionsPanel/VBox/InputRow/SendButton
@onready var mic_btn: Button = $CaptionsPanel/VBox/InputRow/InputContainer/HBox/MicButton
@onready var status_text_bottom: Label = $AudioVisualizer/StatusText
@onready var wave_left_container: HBoxContainer = $AudioVisualizer/WaveLeft
@onready var wave_right_container: HBoxContainer = $AudioVisualizer/WaveRight
@onready var clock_label: Label = $LeftPanel/BottomStatus/VBox/ClockContainer/ClockLabel
@onready var date_label: Label = $LeftPanel/BottomStatus/VBox/ClockContainer/DateLabel
@onready var module_overlay: PanelContainer = $ModuleOverlay
@onready var module_title: Label = $ModuleOverlay/VBox/Header/Title
@onready var module_content: RichTextLabel = $ModuleOverlay/VBox/Scroll/Content
@onready var module_live_indicator: Label = $ModuleOverlay/VBox/Header/LiveIndicator
@onready var status_indicator_top: Label = $TopHeader/SystemStatus
@onready var status_indicator_left: Label = $LeftPanel/BottomStatus/VBox/OnlineLabel
@onready var health_label: RichTextLabel = $LeftPanel/BottomStatus/VBox/HealthLabel
@onready var top_header: VBoxContainer = $TopHeader

# Live Telemetry Badges
@onready var emotion_badge: Label = $TopHeader/TelemetryBar/EmotionBadge
@onready var trust_badge: Label = $TopHeader/TelemetryBar/TrustBadge
@onready var user_badge: Label = $TopHeader/TelemetryBar/UserBadge
@onready var model_badge: Label = $TopHeader/TelemetryBar/ModelBadge

# Plugin buttons
@onready var plugin_buttons := {
	"CONVERSATION": $LeftPanel/PluginsList/BtnConversation,
	"MEMORY": $LeftPanel/PluginsList/BtnMemory,
	"TRUST ENGINE": $LeftPanel/PluginsList/BtnTrust,
	"EMOTION ENGINE": $LeftPanel/PluginsList/BtnEmotion,
	"ANALYTICS": $LeftPanel/PluginsList/BtnAnalytics,
	"INTEGRATIONS": $LeftPanel/PluginsList/BtnIntegrations,
	"TOOLS": $LeftPanel/PluginsList/BtnTools,
	"SETTINGS": $LeftPanel/PluginsList/BtnSettings,
}

func _load_bridge_token() -> void:
	# main.py passes the token via the environment; a hand-opened editor falls
	# back to the file the bridge writes next to the project.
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

func _new_http(callback: Callable) -> HTTPRequest:
	var client := HTTPRequest.new()
	client.timeout = 10.0
	add_child(client)
	client.request_completed.connect(callback)
	return client

func _ready() -> void:
	_load_bridge_token()

	_http = _new_http(_on_http_completed)
	_http_listen = _new_http(_on_listen_http_completed)
	_http_post = _new_http(_on_post_http_completed)
	_http_module = _new_http(_on_module_http_completed)

	# Connect UI actions
	input_line_edit.text_submitted.connect(_on_input_submitted)
	send_btn.pressed.connect(_on_send_pressed)
	mic_btn.pressed.connect(_on_mic_pressed)
	$ModuleOverlay/VBox/Header/CloseButton.pressed.connect(_close_module_overlay)

	# Connect plugin buttons
	for plugin_name in plugin_buttons:
		var btn: Button = plugin_buttons[plugin_name]
		btn.pressed.connect(func(): _select_plugin(plugin_name))

	# Attach laser beam procedural drawing
	var beam = get_node_or_null("LeftGlowBeam")
	if beam:
		beam.set_script(load("res://scripts/laser_beam.gd"))
		beam.queue_redraw()

	# Connect responsive resize handler
	var vp = get_viewport()
	if vp:
		vp.size_changed.connect(_on_window_resized)
	_apply_responsive_layout(get_viewport_rect().size)

	_select_plugin("CONVERSATION")
	_init_waveform_bars()
	_update_clock()
	_render_offline("CONNECTING")
	_poll_bridge()

func _notification(what: int) -> void:
	if what == NOTIFICATION_RESIZED and is_node_ready():
		_apply_responsive_layout(get_viewport_rect().size)

func _on_window_resized() -> void:
	if is_node_ready():
		_apply_responsive_layout(get_viewport_rect().size)

func _input(event: InputEvent) -> void:
	# Esc cancels voice capture from anywhere, including while typing.
	if is_listening and event.is_action_pressed("ui_cancel"):
		_cancel_listening()
		get_viewport().set_input_as_handled()

# ═══════════════════════════════════════════════════
#  RESPONSIVE UI LAYOUT
# ═══════════════════════════════════════════════════
func _apply_responsive_layout(win_size: Vector2) -> void:
	if not is_inside_tree() or captions_panel == null or module_overlay == null or top_header == null:
		return

	var w := win_size.x
	var h := win_size.y

	# CaptionsPanel: centred in the space right of the plugin column
	var left_clearance := 168.0
	var right_clearance := 30.0
	var avail_w := w - left_clearance - right_clearance
	var target_w := clampf(avail_w, 360.0, 780.0)

	captions_panel.offset_left = -target_w * 0.5
	captions_panel.offset_right = target_w * 0.5
	captions_panel.offset_top = -175.0
	captions_panel.offset_bottom = -50.0

	# Responsive ModuleOverlay
	var overlay_w := clampf(w * 0.68, 420.0, 740.0)
	var overlay_h := clampf(h * 0.65, 300.0, 520.0)
	module_overlay.offset_left = -overlay_w * 0.5
	module_overlay.offset_right = overlay_w * 0.5
	module_overlay.offset_top = -overlay_h * 0.5
	module_overlay.offset_bottom = overlay_h * 0.5

	# Keep TopHeader nicely framed
	var header_half_w := minf(380.0, w * 0.45)
	top_header.offset_left = -header_half_w
	top_header.offset_right = header_half_w

func _process(delta: float) -> void:
	_time += delta
	_poll_timer += delta

	# State poll
	if _poll_timer >= POLL_INTERVAL and _http.get_http_client_status() == HTTPClient.STATUS_DISCONNECTED:
		_poll_timer = 0.0
		_poll_bridge()

	# While listening, poll /listen_status for phase and the measured input level
	if is_listening and _listen_phase != "starting":
		_listen_poll_timer += delta
		if _listen_poll_timer >= LISTEN_POLL_INTERVAL and _listen_client_free():
			_listen_poll_timer = 0.0
			_poll_listen_status()

	# While module overlay is open, poll live module data periodically
	if module_overlay.visible and current_plugin != "CONVERSATION":
		_module_poll_timer += delta
		if _module_poll_timer >= MODULE_POLL_INTERVAL and _http_module.get_http_client_status() == HTTPClient.STATUS_DISCONNECTED:
			_module_poll_timer = 0.0
			_poll_module_endpoint(current_plugin)
		_update_live_indicator()

	# Typewriter effect for speech-to-text dictation
	if _is_typewriting:
		_typewriter_timer += delta
		if _typewriter_timer >= 0.025:
			_typewriter_timer = 0.0
			_typewriter_index += 1
			var typed := _typewriter_text.substr(0, _typewriter_index)
			input_line_edit.text = typed
			input_line_edit.caret_column = typed.length()
			captions_label.text = "🎤 You said: " + typed

			if _typewriter_index >= _typewriter_text.length():
				_is_typewriting = false
				if _typewriter_pending_send:
					_typewriter_pending_send = false
					_finish_speech_respond(_typewriter_text)

	if is_listening and _listen_phase == "listening":
		_listen_elapsed += delta  # interpolate between bridge-reported values
		_update_listening_status_text()

	_input_level = lerpf(_input_level, _input_level_target, 1.0 - exp(-14.0 * delta))
	_update_waveform_bars(delta)
	_update_mic_button()
	_update_clock()

# ═══════════════════════════════════════════════════
#  TELEMETRY: BADGES, HEALTH, MODEL
# ═══════════════════════════════════════════════════
func _expression_color(expression: String) -> Color:
	match expression:
		"HAPPY":
			return Color(0.95, 0.82, 0.25)
		"THINKING":
			return Color(0.25, 0.85, 1.0)
		"CONCERNED":
			return Color(0.98, 0.55, 0.7)
		"CONFUSED":
			return Color(0.42, 1.0, 0.78)
		"SURPRISED":
			return Color(1.0, 0.65, 0.2)
		"SAD":
			return Color(0.45, 0.6, 1.0)
		"ANGRY":
			return Color(1.0, 0.3, 0.3)
		_:
			return Color(0.75, 0.45, 1.0)

func _update_badges() -> void:
	emotion_badge.text = "EMOTION: %s (%.2f)" % [emotion_tendency.to_upper(), engine_intensity]
	emotion_badge.tooltip_text = "Aegis's regulated response tendency from the emotion engine; the face shows %s" % face_expression
	emotion_badge.add_theme_color_override("font_color", _expression_color(face_expression))

	trust_badge.text = "TRUST: %s (%d/100)" % [trust_level_str, trust_score]
	if trust_level_str == "HIGH":
		trust_badge.add_theme_color_override("font_color", Color(0.3, 0.92, 0.55))
	elif trust_level_str == "MEDIUM":
		trust_badge.add_theme_color_override("font_color", Color(0.35, 0.85, 0.95))
	else:
		trust_badge.add_theme_color_override("font_color", Color(1.0, 0.55, 0.35))

	user_badge.text = "IDENTITY: " + active_user.to_upper()
	_update_model_badge()

func _update_model_badge() -> void:
	var llm: Dictionary = _health.get("llm", {})
	var llm_status := str(llm.get("status", "UNKNOWN"))
	var model_name := str(_model.get("model", "?"))
	var label := ""
	if not bool(_model.get("configured", false)):
		label = "MODEL: OFFLINE REPLIES"
	elif llm_status.begins_with("ERROR"):
		label = "MODEL: %s (FALLBACK)" % model_name
	else:
		label = "MODEL: %s" % model_name
	model_badge.text = label
	model_badge.add_theme_color_override("font_color", Color(_status_color(llm_status)))
	var source := str(_model.get("last_reply_source", ""))
	model_badge.tooltip_text = "%s %s — %s\nLast reply from: %s" % [
		str(_model.get("provider", "?")), model_name, str(llm.get("detail", llm_status)),
		source if source != "" and source != "<null>" else "(no reply yet)"]

func _status_color(st: String) -> String:
	var s := st.to_upper()
	if s in ["OK", "ONLINE", "READY", "CONNECTED", "ENABLED"]:
		return GREEN
	if s.begins_with("CONFIGURED") or s in ["UNTESTED", "NOT SEEN", "STALE", "CHECKING", "NOT CONFIGURED"]:
		return AMBER
	return RED

func _health_row(label: String, key: String) -> String:
	var entry: Dictionary = _health.get(key, {})
	var st := str(entry.get("status", "UNKNOWN"))
	var short := st.split(" (")[0]
	return "[color=%s]●[/color] [color=#cbd5e1]%s[/color] [color=%s]%s[/color]" % [
		_status_color(st), label, _status_color(st), short]

func _render_health() -> void:
	health_label.text = "\n".join([
		_health_row("LLM", "llm"),
		_health_row("MIC", "stt"),
		_health_row("VOICE", "tts"),
	])
	var details := PackedStringArray()
	for pair in [["LLM", "llm"], ["Microphone", "stt"], ["Voice output", "tts"]]:
		var entry: Dictionary = _health.get(pair[1], {})
		details.append("%s: %s — %s" % [pair[0], str(entry.get("status", "?")), str(entry.get("detail", ""))])
	health_label.tooltip_text = "\n".join(details)

	# Overall: online only says the bridge answered; name what is degraded.
	var degraded := PackedStringArray()
	var llm_st := str(_health.get("llm", {}).get("status", ""))
	if llm_st.begins_with("ERROR"):
		degraded.append("LLM ERROR")
	elif llm_st == "NOT CONFIGURED":
		degraded.append("OFFLINE REPLIES")
	if str(_health.get("stt", {}).get("status", "")) == "UNAVAILABLE":
		degraded.append("NO MIC")
	if str(_health.get("tts", {}).get("status", "")) in ["ERROR", "UNAVAILABLE", "NO_VOICE"]:
		degraded.append("NO VOICE")

	if degraded.is_empty():
		status_indicator_top.text = "● SYSTEM ONLINE ●"
		_set_label_color(status_indicator_top, Color(GREEN))
	else:
		status_indicator_top.text = "● ONLINE · %s ●" % " · ".join(degraded)
		_set_label_color(status_indicator_top, Color(AMBER))
	status_indicator_top.tooltip_text = health_label.tooltip_text

	status_indicator_left.text = "● BRIDGE %d ms" % _bridge_latency_ms if _bridge_latency_ms >= 0 else "● BRIDGE ONLINE"
	_set_label_color(status_indicator_left, Color(GREEN))
	status_indicator_left.tooltip_text = "Round trip of the last /state poll"

func _set_label_color(label: Label, color: Color) -> void:
	label.modulate = Color.WHITE
	label.add_theme_color_override("font_color", color)

func _render_offline(reason: String) -> void:
	_bridge_online = false
	_health = {}
	var auth := reason == "AUTH"
	var col := Color(AMBER) if auth or reason == "CONNECTING" else Color(RED)
	status_indicator_top.text = "● BRIDGE AUTH ERROR ●" if auth else ("● CONNECTING ●" if reason == "CONNECTING" else "● SYSTEM OFFLINE ●")
	_set_label_color(status_indicator_top, col)
	status_indicator_top.tooltip_text = "The Aegis bridge (aegis_bridge.py) is not answering"
	status_indicator_left.text = "● BRIDGE AUTH ERROR" if auth else ("● CONNECTING" if reason == "CONNECTING" else "● BRIDGE OFFLINE")
	_set_label_color(status_indicator_left, col)
	health_label.text = "[color=%s]subsystems unknown while the bridge is %s[/color]" % [MUTED, "rejecting the token" if auth else "unreachable"]
	health_label.tooltip_text = ""
	model_badge.text = "MODEL: --"
	model_badge.add_theme_color_override("font_color", Color(MUTED))
	trust_badge.text = "TRUST: --"
	emotion_badge.text = "EMOTION: --"
	if reason != "CONNECTING":
		status_text_bottom.text = "BRIDGE TOKEN REJECTED" if auth else "AEGIS IS OFFLINE (START THE BRIDGE)"
	if is_listening:
		_reset_listening_ui()
	face.apply_offline()

# ═══════════════════════════════════════════════════
#  WAVEFORM: MEASURED MIC LEVEL / STATE
# ═══════════════════════════════════════════════════
func _init_waveform_bars() -> void:
	for i in range(WAVE_BAR_COUNT):
		_wave_bars_left.append(_new_wave_bar(wave_left_container))
		_wave_bars_right.append(_new_wave_bar(wave_right_container))

func _new_wave_bar(container: HBoxContainer) -> ColorRect:
	var bar := ColorRect.new()
	bar.custom_minimum_size = Vector2(2, 3)
	bar.color = Color(0.65, 0.35, 0.95, 0.75)
	# Without this the container stretches every bar to the tallest one.
	bar.size_flags_vertical = Control.SIZE_SHRINK_CENTER
	container.add_child(bar)
	return bar

func _update_waveform_bars(_delta: float) -> void:
	# Listening: bar height is the measured microphone level, so the user can
	# see whether they are being heard. Speaking/thinking: a state animation
	# (speech output audio is not exposed). Idle/offline: flat.
	var col := Color(0.65, 0.35, 0.95, 0.75)
	var mode := "idle"
	if not _bridge_online:
		mode = "offline"
		col = Color(0.45, 0.4, 0.5, 0.5)
	elif is_listening and _listen_phase == "listening":
		mode = "mic"
		col = Color(0.3, 0.92, 0.55, 0.9) if _speech_detected else Color(0.55, 0.8, 1.0, 0.85)
	elif _listen_phase == "transcribing" or status == "transcribing":
		mode = "sweep"
		col = Color(0.25, 0.85, 1.0, 0.8)
	elif status == "speaking":
		mode = "speak"
	elif status == "thinking":
		mode = "sweep"

	for i in range(WAVE_BAR_COUNT):
		var curve: float = sin(float(i + 1) / float(WAVE_BAR_COUNT + 1) * PI)
		var h := 3.0
		match mode:
			"mic":
				# Small per-bar texture so a steady level doesn't look frozen.
				var texture := 0.75 + 0.25 * sin(_time * 11.0 + i * 1.7)
				h = 3.0 + _input_level * 24.0 * curve * texture
			"speak":
				h = 3.0 + curve * (8.0 + (sin(_time * 7.0 + i * 0.8) * 0.5 + 0.5) * 12.0)
			"sweep":
				var pos := fmod(_time * 1.2, 1.0) * float(WAVE_BAR_COUNT)
				h = 3.0 + 10.0 * maxf(0.0, 1.0 - absf(float(i) - pos) / 3.0)
			"idle":
				h = 3.0 + curve * 2.0
			_:
				h = 2.0
		_wave_bars_left[WAVE_BAR_COUNT - 1 - i].custom_minimum_size.y = h
		_wave_bars_right[i].custom_minimum_size.y = h
		_wave_bars_left[WAVE_BAR_COUNT - 1 - i].color = col
		_wave_bars_right[i].color = col

# ═══════════════════════════════════════════════════
#  CLOCK
# ═══════════════════════════════════════════════════
func _update_clock() -> void:
	var dt = Time.get_datetime_dict_from_system()
	var hour: int = dt.hour
	var ampm := "AM"
	if hour >= 12:
		ampm = "PM"
	var display_hour := hour % 12
	if display_hour == 0:
		display_hour = 12
	clock_label.text = "%02d:%02d %s" % [display_hour, dt.minute, ampm]

	var months = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"]
	var month_str = months[dt.month - 1]
	date_label.text = "%d %s %d" % [dt.day, month_str, dt.year]

# ═══════════════════════════════════════════════════
#  PLUGIN NAVIGATION & CONNECTED ENDPOINTS
# ═══════════════════════════════════════════════════
func _select_plugin(plugin_name: String) -> void:
	current_plugin = plugin_name

	for name in plugin_buttons:
		var btn: Button = plugin_buttons[name]
		var is_active = (name == plugin_name)
		if is_active:
			btn.add_theme_color_override("font_color", Color(1.0, 1.0, 1.0, 1.0))
			var active_sb := StyleBoxFlat.new()
			active_sb.bg_color = Color(0.18, 0.09, 0.28, 0.85)
			active_sb.border_color = Color(0.65, 0.35, 0.95, 0.9)
			active_sb.set_border_width_all(1)
			active_sb.set_corner_radius_all(12)
			active_sb.content_margin_left = 10
			active_sb.content_margin_right = 10
			active_sb.content_margin_top = 6
			active_sb.content_margin_bottom = 6
			btn.add_theme_stylebox_override("normal", active_sb)
			btn.add_theme_stylebox_override("hover", active_sb)
		else:
			btn.add_theme_color_override("font_color", Color(0.72, 0.70, 0.80, 0.85))
			var empty_sb := StyleBoxEmpty.new()
			empty_sb.content_margin_left = 10
			empty_sb.content_margin_right = 10
			empty_sb.content_margin_top = 6
			empty_sb.content_margin_bottom = 6
			btn.add_theme_stylebox_override("normal", empty_sb)

			var hover_sb := StyleBoxFlat.new()
			hover_sb.bg_color = Color(0.12, 0.08, 0.20, 0.5)
			hover_sb.set_corner_radius_all(10)
			hover_sb.content_margin_left = 10
			hover_sb.content_margin_right = 10
			hover_sb.content_margin_top = 6
			hover_sb.content_margin_bottom = 6
			btn.add_theme_stylebox_override("hover", hover_sb)

	if plugin_name != "CONVERSATION":
		module_title.text = plugin_name
		module_overlay.visible = true
		module_content.text = "[color=%s]Loading %s...[/color]" % [MUTED, plugin_name.to_lower()]
		_module_last_ok_ms = 0
		_module_last_failed = false
		_poll_module_endpoint(plugin_name)
	else:
		module_overlay.visible = false

	_apply_responsive_layout(get_viewport_rect().size)

func _close_module_overlay() -> void:
	module_overlay.visible = false
	_select_plugin("CONVERSATION")

func _update_live_indicator() -> void:
	var age := (Time.get_ticks_msec() - _module_last_ok_ms) / 1000.0
	if _module_last_ok_ms > 0 and age <= MODULE_STALE_AFTER_S and not _module_last_failed:
		module_live_indicator.text = "● LIVE"
		module_live_indicator.add_theme_color_override("font_color", Color(GREEN))
	elif _module_last_ok_ms > 0:
		module_live_indicator.text = "● STALE %ds" % int(age)
		module_live_indicator.add_theme_color_override("font_color", Color(AMBER))
	else:
		module_live_indicator.text = "● NO DATA" if _module_last_failed else "● LOADING"
		module_live_indicator.add_theme_color_override("font_color", Color(RED if _module_last_failed else MUTED))

func _poll_module_endpoint(plugin_name: String) -> void:
	if _http_module.get_http_client_status() != HTTPClient.STATUS_DISCONNECTED:
		return

	var ep := ""
	match plugin_name:
		"MEMORY":
			ep = "/memory"
		"TRUST ENGINE":
			ep = "/trust"
		"EMOTION ENGINE":
			ep = "/emotion"
		"ANALYTICS":
			ep = "/analytics"
		"INTEGRATIONS":
			ep = "/integrations"
		"TOOLS":
			ep = "/tools"
		"SETTINGS":
			ep = "/settings"
		_:
			return

	_http_module.request(BRIDGE_URL + ep, _bridge_headers(), HTTPClient.METHOD_GET)

func _on_module_http_completed(_result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	if response_code != 200:
		_module_last_failed = true
		if _module_last_ok_ms == 0:
			module_content.text = "[color=%s]Failed to fetch live data from the bridge (%d). Ensure the Aegis bridge is running.[/color]" % [RED, response_code]
		return

	var parsed = JSON.parse_string(body.get_string_from_utf8())
	if typeof(parsed) != TYPE_DICTIONARY:
		_module_last_failed = true
		return
	_module_last_failed = false
	_module_last_ok_ms = Time.get_ticks_msec()

	match current_plugin:
		"MEMORY":
			_render_memory_view(parsed)
		"TRUST ENGINE":
			_render_trust_view(parsed)
		"EMOTION ENGINE":
			_render_emotion_view(parsed)
		"ANALYTICS":
			_render_analytics_view(parsed)
		"INTEGRATIONS":
			_render_integrations_view(parsed)
		"TOOLS":
			_render_tools_view(parsed)
		"SETTINGS":
			_render_settings_view(parsed)

func _s(value, fallback := "") -> String:
	# JSON null arrives as null; never print "<null>".
	return fallback if value == null else str(value)

func _render_memory_view(data: Dictionary) -> void:
	var active_u := _s(data.get("active_user"), "Unknown")
	var known_users: Array = data.get("known_users", [])
	var facts: Dictionary = data.get("facts", {})
	var turns: Array = data.get("recent_turns", [])
	var storage_file := _s(data.get("storage_file"), "memory.json")

	var bb := "[b][color=#c084fc]MEMORY SUBSYSTEM (MULTI-USER PERSISTENCE)[/color][/b]\n"
	bb += "• [color=#38bdf8]Active User:[/color] [b]%s[/b]  |  [color=#38bdf8]Storage Path:[/color] %s\n" % [active_u, storage_file.get_file()]
	bb += "• [color=#38bdf8]Known Users (%d):[/color] %s\n\n" % [known_users.size(), ", ".join(known_users)]

	bb += "[b][color=#c084fc]DURABLE FACTS ABOUT %s:[/color][/b]\n" % active_u.to_upper()
	if facts.is_empty():
		bb += "  [color=#94a3b8](No durable facts remembered yet)[/color]\n"
	else:
		for k in facts:
			if not str(k).begins_with("_"):
				bb += "  • [color=#e2e8f0]%s:[/color] [color=#38bdf8]%s[/color]\n" % [k, str(facts[k])]

	bb += "\n[b][color=#c084fc]RECENT CONVERSATION EPISODES:[/color][/b]\n"
	if turns.is_empty():
		bb += "  [color=#94a3b8](No turns in active context)[/color]\n"
	else:
		for t in turns:
			var role := _s(t.get("role"))
			var content := _s(t.get("content"))
			if role == "user":
				bb += "[color=#4ade80]You:[/color] %s\n" % content
			else:
				bb += "[color=#c084fc]Aegis:[/color] %s\n" % content
	module_content.text = bb

func _render_trust_view(data: Dictionary) -> void:
	var u := _s(data.get("user"), "Unknown")
	var lvl := _s(data.get("trust_level"), "LOW")
	var score: int = int(data.get("score", 0))
	var scaled: int = int(data.get("scaled_score", 0))
	var is_guest: bool = data.get("is_guest", true)
	var pts: Dictionary = data.get("points_breakdown", {})
	var basis := _s(data.get("identity_basis"), "unknown")
	var reason := _s(data.get("reason"))
	var allowed: Array = data.get("allowed_skills", [])

	var lvl_color := "#4ade80" if lvl == "HIGH" else ("#38bdf8" if lvl == "MEDIUM" else "#fb923c")

	var bb := "[b][color=#38bdf8]TRUST[/color][/b]\n"
	bb += "• [color=#94a3b8]Speaker:[/color] [b]%s[/b] [color=#94a3b8](%s)[/color]\n" % [u, basis]
	bb += "• [color=#94a3b8]Trust Level:[/color] [b][color=%s]%s[/color][/b]\n" % [lvl_color, lvl]
	bb += "• [color=#94a3b8]Score:[/color] [b][color=%s]%d / 100[/color][/b] (raw %d pts)\n" % [lvl_color, scaled, score]
	bb += "  [color=#94a3b8]%s[/color]\n\n" % reason

	bb += "[b][color=#38bdf8]POINT SIGNALS:[/color][/b]\n"
	bb += "  • Confirmed name: [color=#4ade80]+%d pts[/color] (%s)\n" % [pts.get("known_relationship", 0), ("guest, no name" if is_guest else "self-declared, not verified")]
	bb += "  • Interaction history: [color=#4ade80]+%d pts[/color] (%d turns)\n" % [pts.get("interaction_history", 0), data.get("turn_count", 0)]
	bb += "  • Correction penalty: [color=#f87171]%d pts[/color]\n\n" % [pts.get("correction_penalty", 0)]

	bb += "[b][color=#38bdf8]PERMISSIONS:[/color][/b]\n"
	bb += "  • Skills allowed (independent of trust): %s" % (", ".join(allowed) if not allowed.is_empty() else "none")
	module_content.text = bb

func _render_emotion_view(data: Dictionary) -> void:
	var emot := _s(data.get("emotion"), "NEUTRAL")
	var valence := _s(data.get("valence"), "NEUTRAL")
	var last_input := _s(data.get("last_user_input"))
	var intensity: float = float(data.get("intensity", 0.0))
	var confidence: float = float(data.get("confidence", 0.0))
	var user_emotion := _s(data.get("user_emotion"), "(not observed yet)")

	var bb := "[b][color=#e879f9]EMOTION STATE[/color][/b]\n"
	bb += "• [color=#94a3b8]Aegis tendency:[/color] [b][color=#c084fc]%s[/color][/b] (intensity %.2f, confidence %.2f)\n" % [emot, intensity, confidence]
	bb += "• [color=#94a3b8]Face shows:[/color] [b]%s[/b]\n" % face_expression
	bb += "• [color=#94a3b8]Valence:[/color] [b]%s[/b] (%.2f)\n" % [valence, float(data.get("valence_score", 0.0))]
	bb += "• [color=#94a3b8]Observed in user this turn:[/color] %s\n" % user_emotion
	bb += "• [color=#94a3b8]Provider:[/color] %s\n\n" % _s(data.get("provider"), "unknown")

	bb += "[b][color=#e879f9]LAST APPRAISED INPUT:[/color][/b]\n"
	if last_input.is_empty():
		bb += "  [color=#94a3b8](No previous utterance)[/color]\n"
	else:
		bb += "  \"%s\"\n" % last_input
	module_content.text = bb

func _render_analytics_view(data: Dictionary) -> void:
	var uptime := _s(data.get("uptime_formatted"), "00:00:00")
	var reqs: int = int(data.get("total_requests", 0))
	var failed: int = int(data.get("failed_requests", 0))
	var last_error := _s(data.get("last_error"))
	var lat: float = float(data.get("last_latency_ms", 0.0))
	var turns: int = int(data.get("total_turns", 0))
	var facts: int = int(data.get("total_facts_stored", 0))
	var llm: Dictionary = data.get("llm", {})

	var bb := "[b][color=#4ade80]RUNTIME ANALYTICS[/color][/b]\n"
	bb += "• [color=#94a3b8]Uptime:[/color] [b]%s[/b]\n" % uptime
	bb += "• [color=#94a3b8]LLM:[/color] %s %s" % [_s(llm.get("provider"), "?"), _s(llm.get("model"), "?")]
	if not bool(llm.get("configured", false)):
		bb += " [color=#fbbf24](no %s: offline replies)[/color]" % _s(llm.get("api_key_env"), "API key")
	bb += "\n  [color=#94a3b8]Model replies: %d · last reply from: %s[/color]\n\n" % [
		int(llm.get("model_replies", 0)), _s(llm.get("last_reply_source"), "(none yet)")]

	bb += "[b][color=#4ade80]REQUESTS:[/color][/b]\n"
	bb += "  • Processed: [b]%d[/b]  |  Failed: [b][color=%s]%d[/color][/b]\n" % [reqs, (RED if failed > 0 else GREEN), failed]
	if not last_error.is_empty():
		bb += "  • Last error: [color=#f87171]%s[/color]\n" % last_error
	bb += "  • Last latency: [b][color=#38bdf8]%.1f ms[/color][/b]\n" % lat
	bb += "  • Bridge round trip (UI poll): [b]%s[/b]\n" % ("%d ms" % _bridge_latency_ms if _bridge_latency_ms >= 0 else "n/a")
	bb += "  • Stored dialogue turns: [b]%d[/b]\n" % turns
	bb += "  • Stored facts: [b]%d[/b]" % facts
	module_content.text = bb

func _render_integrations_view(data: Dictionary) -> void:
	var bridge: Dictionary = data.get("python_bridge", {})
	var llm: Dictionary = data.get("llm", {})
	var stt: Dictionary = data.get("speech_stt", {})
	var tts: Dictionary = data.get("speech_tts", {})
	var godot: Dictionary = data.get("godot_frontend", {})
	var skills: Dictionary = data.get("skills", {})

	var bb := "[b][color=#f472b6]SUBSYSTEM STATUS[/color][/b]\n\n"
	var b_status := _s(bridge.get("status"), "UNKNOWN")
	bb += "• [color=#38bdf8]Python bridge:[/color] [color=%s]%s[/color] (%s)\n" % [_status_color(b_status), b_status, _s(bridge.get("endpoint"))]
	var l_status := _s(llm.get("status"), "UNKNOWN")
	bb += "• [color=#38bdf8]LLM (%s):[/color] [color=%s]%s[/color] — %s\n" % [_s(llm.get("provider"), "?"), _status_color(l_status), l_status, _s(llm.get("model"))]
	bb += "  [color=#94a3b8]model from %s · reply chain: %s · %s[/color]\n" % [
		_s(llm.get("model_source"), "?"), " → ".join(llm.get("backends", [])), _s(llm.get("detail"))]
	if not _s(llm.get("last_error")).is_empty():
		bb += "  [color=#f87171]%s[/color]\n" % _s(llm.get("last_error"))
	var s_status := _s(stt.get("status"), "UNKNOWN")
	bb += "• [color=#38bdf8]Speech-to-text:[/color] [color=%s]%s[/color] (%s)\n  [color=#94a3b8]%s[/color]\n" % [_status_color(s_status), s_status, _s(stt.get("locale")), _s(stt.get("detail"))]
	var t_status := _s(tts.get("status"), "UNKNOWN")
	bb += "• [color=#38bdf8]Text-to-speech:[/color] [color=%s]%s[/color] (%s)\n  [color=#94a3b8]%s[/color]\n" % [_status_color(t_status), t_status, _s(tts.get("engine")), _s(tts.get("detail"))]
	var u_status := _s(godot.get("status"), "UNKNOWN")
	bb += "• [color=#38bdf8]Godot frontend:[/color] [color=%s]%s[/color]\n" % [_status_color(u_status), u_status]
	bb += "• [color=#38bdf8]Skills:[/color]\n"
	for skill_name in skills:
		var sk: String = str(skills[skill_name])
		bb += "  • %s: [color=%s]%s[/color]\n" % [skill_name, _status_color(sk), sk]
	module_content.text = bb

func _render_tools_view(data: Dictionary) -> void:
	var tools_list: Array = data.get("tools", [])

	var bb := "[b][color=#fb923c]TOOL REGISTRY[/color][/b]\n"
	bb += "Function-calling schemas offered to the cloud model (%s):\n\n" % _s(_model.get("model"), "not connected")

	for t in tools_list:
		var fn_name := _s(t.get("name"))
		var desc := _s(t.get("description"))
		var params: Dictionary = t.get("parameters", {})
		bb += "• [b][color=#fbbf24]%s[/color][/b]\n  %s\n" % [fn_name, desc]
		if not params.is_empty():
			var p_keys := []
			for pk in params:
				p_keys.append(str(pk))
			bb += "  [color=#94a3b8]Parameters: %s[/color]\n\n" % ", ".join(p_keys)
		else:
			bb += "\n"

	var allowed: Array = data.get("allowed_skills", [])
	bb += "[color=#38bdf8]Allowed by brain/permission.py:[/color] %s" % ", ".join(allowed)
	module_content.text = bb

func _render_settings_view(data: Dictionary) -> void:
	var configured := bool(data.get("model_configured", false))
	var bb := "[b][color=#a78bfa]SYSTEM CONFIGURATION[/color][/b] [color=#94a3b8](read-only, from the running bridge)[/color]\n\n"
	bb += "• [color=#38bdf8]Active identity:[/color] [b]%s[/b]\n" % _s(data.get("active_user"), "Guest")
	bb += "• [color=#38bdf8]Bridge endpoint:[/color] %s\n" % _s(data.get("bridge_url"), BRIDGE_URL)
	bb += "• [color=#38bdf8]Language model:[/color] %s %s [color=#94a3b8](%s)[/color]\n" % [
		_s(data.get("provider"), "?"), _s(data.get("model"), "?"), _s(data.get("model_source"), "?")]
	if configured:
		bb += "  [color=%s]API key present (%s)[/color]\n" % [GREEN, _s(data.get("api_key_env"))]
	else:
		bb += "  [color=%s]No %s set: replies come from the offline backend[/color]\n" % [AMBER, _s(data.get("api_key_env"), "API key")]
	bb += "• [color=#38bdf8]Reply chain:[/color] %s\n" % " → ".join(data.get("reply_backends", []))
	bb += "• [color=#38bdf8]Emotion provider:[/color] %s\n" % _s(data.get("emotion_provider"), "unknown")
	bb += "• [color=#38bdf8]Conversation language:[/color] %s\n" % _s(data.get("language"), "(not detected yet)")
	bb += "• [color=#38bdf8]Speech recognition:[/color] %s · waits %ss for speech · %ss phrase limit\n" % [
		_s(data.get("stt_locale"), "?"), _s(data.get("stt_timeout_s"), "?"), _s(data.get("stt_phrase_limit_s"), "?")]
	bb += "• [color=#38bdf8]Speech output:[/color] %s ([color=%s]%s[/color])\n" % [
		_s(data.get("tts_engine"), "?"), _status_color(_s(data.get("tts_status"))), _s(data.get("tts_status"), "?")]
	bb += "• [color=#38bdf8]UI poll interval:[/color] %.2fs (this client)" % POLL_INTERVAL
	module_content.text = bb

# ═══════════════════════════════════════════════════
#  BRIDGE POLLING (state)
# ═══════════════════════════════════════════════════
func _poll_bridge() -> void:
	_poll_sent_ms = Time.get_ticks_msec()
	_http.request(BRIDGE_URL + "/state", _bridge_headers(), HTTPClient.METHOD_GET)

func _on_http_completed(_result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	if response_code == 401:
		# Bridge restarted with a new token, or we never had one: re-read it.
		_load_bridge_token()
		_render_offline("AUTH")
		return
	if response_code != 200:
		_render_offline("OFFLINE")
		return

	var parsed = JSON.parse_string(body.get_string_from_utf8())
	if typeof(parsed) != TYPE_DICTIONARY:
		return

	var was_online := _bridge_online
	_bridge_online = true
	_bridge_latency_ms = Time.get_ticks_msec() - _poll_sent_ms

	status = _s(parsed.get("status"), "ready")
	emotion_tendency = _s(parsed.get("emotion_tendency"), _s(parsed.get("emotion"), "neutral").to_lower())
	engine_intensity = float(parsed.get("emotion_intensity", 0.0))
	trust_level_str = _s(parsed.get("trust"), "LOW")
	trust_score = int(parsed.get("trust_score", 0))
	active_user = _s(parsed.get("user"), "Guest")
	var h = parsed.get("health", {})
	_health = h if typeof(h) == TYPE_DICTIONARY else {}
	var m = parsed.get("model", {})
	_model = m if typeof(m) == TYPE_DICTIONARY else {}
	var f = parsed.get("face", {})
	if typeof(f) == TYPE_DICTIONARY:
		face_expression = _s(f.get("expression"), "NEUTRAL")

	face.apply_bridge_state(parsed, is_listening)

	# Captions: only replace when the reply actually changed, so "You: ..."
	# stays visible until Aegis answers.
	var reply := _s(parsed.get("reply"))
	if reply != "" and reply != reply_text:
		reply_text = reply
		if not _is_typewriting and not is_listening:
			captions_label.text = reply_text

	_update_badges()
	_render_health()

	if is_listening or _is_typewriting:
		return

	match status:
		"speaking":
			status_text_bottom.text = "AEGIS IS SPEAKING"
		"thinking":
			status_text_bottom.text = "AEGIS IS THINKING..."
		"transcribing":
			status_text_bottom.text = "DECODING SPEECH..."
		"listening":
			status_text_bottom.text = "LISTENING..."
		"ready":
			status_text_bottom.text = "READY · TYPE OR PRESS THE MIC"
		_:
			status_text_bottom.text = "AEGIS " + status.to_upper()
	if not was_online and reply_text != "":
		captions_label.text = reply_text

# ═══════════════════════════════════════════════════
#  TEXT INPUT
# ═══════════════════════════════════════════════════
func _on_input_submitted(_text: String) -> void:
	_send_user_message()

func _on_send_pressed() -> void:
	_send_user_message()

func _send_user_message() -> void:
	var text := input_line_edit.text.strip_edges()
	if text.is_empty():
		return
	if is_listening:
		_cancel_listening()
	input_line_edit.clear()

	captions_label.text = "You: " + text
	status_text_bottom.text = "AEGIS IS THINKING..."
	_post("/respond", {"text": text})

func _post(path: String, payload: Dictionary) -> void:
	_post_queue.append([path, JSON.stringify(payload)])
	_flush_post_queue()

func _flush_post_queue() -> void:
	if _post_queue.is_empty() or _http_post.get_http_client_status() != HTTPClient.STATUS_DISCONNECTED:
		return
	var item: Array = _post_queue.pop_front()
	var err := _http_post.request(BRIDGE_URL + item[0], _bridge_headers(true), HTTPClient.METHOD_POST, item[1])
	if err != OK:
		_post_queue.push_front(item)

func _on_post_http_completed(_result: int, response_code: int, _headers: PackedStringArray, _body: PackedByteArray) -> void:
	if response_code != 200:
		captions_label.text = "Message not delivered (bridge returned %d). Is Aegis running?" % response_code
		status_text_bottom.text = "MESSAGE FAILED"
	_flush_post_queue()

# ═══════════════════════════════════════════════════
#  VOICE INPUT (MIC BUTTON, LEVEL METER, LIVE SPEECH TYPING)
# ═══════════════════════════════════════════════════
func _listen_client_free() -> bool:
	return _http_listen.get_http_client_status() == HTTPClient.STATUS_DISCONNECTED and _pending_voice_request == ""

func _mic_block_reason() -> String:
	if not _bridge_online:
		return "The Aegis bridge is offline"
	var stt: Dictionary = _health.get("stt", {})
	if str(stt.get("status", "")) == "UNAVAILABLE":
		return "Microphone unavailable: " + str(stt.get("detail", ""))
	if status == "speaking":
		return "Wait for Aegis to finish speaking"
	if status == "thinking":
		return "Aegis is still answering"
	if _is_typewriting:
		return "Sending what you said..."
	return ""

func _update_mic_button() -> void:
	if is_listening:
		mic_btn.disabled = false
		if _listen_phase == "transcribing":
			mic_btn.modulate = Color(0.25, 0.85, 1.0)
			mic_btn.tooltip_text = "Converting speech to text (click or Esc to cancel)"
		else:
			# Pulse with the measured input level; green once speech is detected.
			var base := Color(0.3, 0.95, 0.55) if _speech_detected else Color(0.85, 0.35, 1.0)
			var glow := 0.75 + 0.6 * _input_level + 0.1 * sin(_time * 6.0)
			mic_btn.modulate = Color(base.r * glow, base.g * glow, base.b * glow)
			mic_btn.tooltip_text = "Listening (click or Esc to cancel)"
		return
	var blocked := _mic_block_reason()
	mic_btn.disabled = blocked != ""
	mic_btn.modulate = Color(1, 1, 1, 0.35) if mic_btn.disabled else Color(1, 1, 1, 1)
	mic_btn.tooltip_text = blocked if blocked != "" else "Speak to Aegis"

func _update_listening_status_text() -> void:
	if _speech_detected:
		status_text_bottom.text = "HEARING YOU..."
		captions_label.text = "🎤  Hearing you... pause when you're done."
	else:
		var left := maxi(0, int(ceil(_listen_timeout - _listen_elapsed)))
		status_text_bottom.text = "LISTENING · SPEAK NOW (%ds)" % left
		captions_label.text = "🎤  Listening... speak now. (Esc to cancel)"

func _on_mic_pressed() -> void:
	if is_listening:
		_cancel_listening()
	elif _mic_block_reason() == "":
		_start_listening()

func _start_listening() -> void:
	if not _listen_client_free():
		return

	is_listening = true
	_listen_phase = "starting"
	_listen_poll_timer = 0.0
	_listen_elapsed = 0.0
	_speech_detected = false
	_input_level_target = 0.0
	_cancel_requested = false

	captions_label.text = "🎤  Opening the microphone..."
	status_text_bottom.text = "STARTING MICROPHONE..."

	_pending_voice_request = "listen_start"
	_http_listen.request(BRIDGE_URL + "/listen", _bridge_headers(), HTTPClient.METHOD_POST, "")

func _reset_listening_ui() -> void:
	is_listening = false
	_listen_phase = "idle"
	_input_level_target = 0.0
	_speech_detected = false

func _cancel_listening() -> void:
	_reset_listening_ui()
	status_text_bottom.text = "VOICE INPUT CANCELLED"
	captions_label.text = reply_text

	if _listen_client_free():
		_send_listen_cancel()
	else:
		_cancel_requested = true  # sent as soon as the in-flight request returns

func _send_listen_cancel() -> void:
	_cancel_requested = false
	_pending_voice_request = "listen_cancel"
	_http_listen.request(BRIDGE_URL + "/listen_cancel", _bridge_headers(), HTTPClient.METHOD_POST, "")

func _poll_listen_status() -> void:
	_pending_voice_request = "listen_poll"
	_http_listen.request(BRIDGE_URL + "/listen_status", _bridge_headers(), HTTPClient.METHOD_GET)

func _on_listen_http_completed(_result: int, response_code: int, _headers: PackedStringArray, body: PackedByteArray) -> void:
	var req_type := _pending_voice_request
	_pending_voice_request = ""

	if _cancel_requested:
		_send_listen_cancel()
		return
	# A response that arrives after the user cancelled must not act.
	if not is_listening and req_type in ["listen_start", "listen_poll"]:
		return

	if response_code != 200:
		if req_type in ["listen_start", "listen_poll"]:
			_finish_listening_error("Voice service unavailable (bridge returned %d)." % response_code)
		return

	var parsed = JSON.parse_string(body.get_string_from_utf8())
	if typeof(parsed) != TYPE_DICTIONARY:
		return

	match req_type:
		"listen_start":
			if parsed.get("started", false):
				_listen_phase = "listening"
				_update_listening_status_text()
			else:
				_finish_listening_error(_refusal_message(_s(parsed.get("reason"))))

		"listen_poll":
			_apply_listen_status(parsed)

func _apply_listen_status(data: Dictionary) -> void:
	_input_level_target = maxf(float(data.get("input_level", 0.0)), float(data.get("input_peak", 0.0)))
	_speech_detected = bool(data.get("speech_detected", false))
	if data.get("elapsed_s") != null:
		_listen_elapsed = float(data.get("elapsed_s"))
	_listen_timeout = float(data.get("timeout_s", _listen_timeout))

	match _s(data.get("listen_status"), "idle"):
		"listening":
			_listen_phase = "listening"
			_update_listening_status_text()
		"transcribing":
			_listen_phase = "transcribing"
			_input_level_target = 0.0
			captions_label.text = "🎤  Converting speech to text..."
			status_text_bottom.text = "DECODING SPEECH..."
		"done":
			var voice_text := _s(data.get("text"))
			if voice_text.is_empty():
				_finish_listening_error("No speech detected.")
			else:
				_start_speech_typewriter(voice_text)
		"error":
			_finish_listening_error(_listen_error_message(_s(data.get("error_kind")), _s(data.get("error"))))
		"idle":
			# Capture ended elsewhere (reset, another client's cancel).
			_reset_listening_ui()
			captions_label.text = reply_text

func _refusal_message(reason: String) -> String:
	match reason:
		"aegis is speaking":
			return "Aegis is still speaking — try again when it finishes."
		"aegis is still answering":
			return "Aegis is still answering — try again in a moment."
		"already listening":
			return "The microphone is already listening."
		_:
			return "Microphone busy. Try again."

func _listen_error_message(kind: String, detail: String) -> String:
	match kind:
		"timeout":
			return "I didn't hear anything — check that your mic isn't muted."
		"no_speech":
			return "I heard sound but couldn't make out words — try speaking closer to the mic."
		"mic_unavailable":
			return "Microphone unavailable: %s" % detail
		"unavailable":
			return "Speech recognition isn't installed (%s)." % detail
		"service_error", "service_timeout":
			return "Speech service problem: %s" % detail
		_:
			return detail if detail != "" else "Speech not recognized."

# ═══════════════════════════════════════════════════
#  LIVE SPEECH TYPING INTO INTERFACE
# ═══════════════════════════════════════════════════
func _start_speech_typewriter(voice_text: String) -> void:
	_reset_listening_ui()

	_typewriter_text = voice_text
	_typewriter_index = 0
	_typewriter_timer = 0.0
	_typewriter_pending_send = true
	_is_typewriting = true

	input_line_edit.clear()
	captions_label.text = "🎤 Transcribing: "
	status_text_bottom.text = "TRANSCRIBED SPEECH"

func _finish_speech_respond(voice_text: String) -> void:
	captions_label.text = "🎤 You said: " + voice_text
	input_line_edit.clear()
	status_text_bottom.text = "AEGIS IS THINKING..."
	_post("/voice_respond", {"text": voice_text})

func _finish_listening_error(error_msg: String) -> void:
	_reset_listening_ui()
	captions_label.text = "🎤 " + error_msg + " You can also type your message."
	status_text_bottom.text = "VOICE INPUT FAILED"
