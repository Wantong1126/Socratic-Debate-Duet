"""Current frame/voicing transport; acquisition and synthesis are elsewhere."""
from .protocol import (
    ORGANISM_FRAME_ADDRESS, ORGANISM_PARAMETER_ORDER, ORGANISM_PROTOCOL_VERSION,
    ORGANISM_STOP_ADDRESS, ORGANISM_VOICE_CAPACITY, ORGANISM_VOICING_ADDRESS,
    ORGANISM_VOICING_PARAMETER_ORDER, OrganismControlFrame, OrganismControlSender,
    OrganismVoicingFrame,
)
