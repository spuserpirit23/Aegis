"""Hardware abstraction layer: devices, embodiments, simulation and UIs.

The cognitive core never imports this package's devices; it receives an
Embodiment's self-description (for honest self-talk) and, through plugins,
only the devices a plugin declared capabilities for.
"""
from .embodiment import (DEFAULT_EMBODIMENT, EMBODIMENT_ENV, Embodiment, available_profiles,
                         build_embodiment, load_embodiment)
from .interfaces import (Conversation, Device, DeviceInfo, Expression, Health, Heard, MotionBase,
                         MoveResult, Reading, Sensor, SpeechInput, SpeechOutput, Spoken, Switch,
                         UserInterface)

__all__ = [
    "DEFAULT_EMBODIMENT", "EMBODIMENT_ENV", "Embodiment", "available_profiles", "build_embodiment",
    "load_embodiment", "Conversation", "Device", "DeviceInfo", "Expression", "Health", "Heard",
    "MotionBase", "MoveResult", "Reading", "Sensor", "SpeechInput", "SpeechOutput", "Spoken",
    "Switch", "UserInterface",
]
