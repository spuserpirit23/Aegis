extends Node
class_name AegisSpeakingController

## Owns the mouth line. Draws the emotional mouth shape handed over by the
## ExpressionController, and while speaking layers a syllable-like opening on
## top of it, so a happy face still smiles as it talks.
##
## Speech output (pyttsx3) does not expose its audio, so the opening is a
## plausible rhythm rather than real lip-sync; it runs only while the bridge
## reports that Aegis is actually speaking.

@export var speaking := false
@export var speech_rate := 4.5  ## syllables per second
@export var max_opening := 11.0  ## pixels the lower lip drops at full opening

@onready var mouth_line: Line2D = $"../GestureRig/FaceRig/Mouth/MouthLine"

var _ready_to_apply := false
var _emotional_shape := PackedVector2Array([Vector2(-18, 0), Vector2(0, 6), Vector2(18, 0)])
var _opening := 0.0         # drawn opening, 0..1
var _target_opening := 0.0  # opening of the current syllable
var _syllable_timer := 0.0
var _rng := RandomNumberGenerator.new()


func _ready() -> void:
	_rng.randomize()
	_ready_to_apply = true
	_draw()


func _process(delta: float) -> void:
	if not _ready_to_apply:
		return
	if speaking:
		_syllable_timer -= delta
		if _syllable_timer <= 0.0:
			# Vary syllable length and openness; occasionally a short pause.
			_syllable_timer = (1.0 / speech_rate) * _rng.randf_range(0.6, 1.4)
			_target_opening = 0.0 if _rng.randf() < 0.15 else _rng.randf_range(0.35, 1.0)
	else:
		_target_opening = 0.0
	var weight := 1.0 - exp(-18.0 * delta)
	var previous := _opening
	_opening = lerpf(_opening, _target_opening, weight)
	if speaking or absf(_opening - previous) > 0.0005 or _opening > 0.001:
		_draw()


func start_speaking() -> void:
	if speaking:
		return
	speaking = true
	_syllable_timer = 0.0


func stop_speaking() -> void:
	speaking = false  # the mouth eases closed in _process


## Called by the ExpressionController whenever the emotional pose changes.
func set_emotional_mouth_shape(points: PackedVector2Array) -> void:
	_emotional_shape = points.duplicate()
	if _ready_to_apply:
		_draw()


func _draw() -> void:
	if _emotional_shape.size() != 3:
		mouth_line.points = _emotional_shape
		return
	# Corners pull in slightly and the centre drops as the mouth opens.
	var squeeze := 3.0 * _opening
	var drop := max_opening * _opening
	mouth_line.points = PackedVector2Array([
		_emotional_shape[0] + Vector2(squeeze, 0),
		_emotional_shape[1] + Vector2(0, drop),
		_emotional_shape[2] - Vector2(squeeze, 0),
	])
