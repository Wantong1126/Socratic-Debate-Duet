"""Shared OpenBCI LSL discovery, connection and declared metadata."""

from dataclasses import dataclass
import xml.etree.ElementTree as ET

from pylsl import StreamInlet, resolve_streams

EXPECTED_CHANNELS = 8


@dataclass(frozen=True)
class LSLStreamMetadata:
    name: str
    stream_type: str
    source_id: str
    uid: str
    hostname: str
    channel_count: int
    nominal_srate: float
    channel_labels: tuple[str, ...]
    channel_units: tuple[str, ...]
    prefiltering: str


def describe_lsl_stream(stream):
    """Extract only transport and channel metadata reported by the LSL source."""
    labels, units, prefiltering = [], [], "unknown"
    try:
        root = ET.fromstring(stream.as_xml())
        channels = root.find("./desc/channels")
        if channels is not None:
            for channel in channels.findall("channel"):
                labels.append((channel.findtext("label") or "unknown").strip())
                units.append((channel.findtext("unit") or "unknown").strip())
        prefiltering = (
            root.findtext("./desc/acquisition/prefiltering")
            or root.findtext("./desc/prefiltering")
            or "unknown"
        ).strip()
    except (AttributeError, ET.ParseError, TypeError):
        pass
    count = int(stream.channel_count())
    labels.extend("unknown" for _ in range(count-len(labels)))
    units.extend("unknown" for _ in range(count-len(units)))
    return LSLStreamMetadata(
        name=stream.name(), stream_type=stream.type(),
        source_id=stream.source_id(), uid=stream.uid(), hostname=stream.hostname(),
        channel_count=count, nominal_srate=float(stream.nominal_srate()),
        channel_labels=tuple(labels[:count]), channel_units=tuple(units[:count]),
        prefiltering=prefiltering,
    )


def list_openbci_lsl(wait_time=5.0, expected_channels=EXPECTED_CHANNELS):
    """Return every eight-channel EEG candidate; selection is a separate step."""
    return [stream for stream in resolve_streams(wait_time=wait_time)
            if stream.type().upper() == "EEG"
            and stream.channel_count() == expected_channels]


def select_openbci_stream(streams, stream_name=None, source_id=None):
    """Select without opening an inlet; reusable for atomic duet validation."""
    if stream_name is not None:
        streams = [stream for stream in streams if stream.name() == stream_name]
    if source_id is not None:
        streams = [stream for stream in streams if stream.source_id() == source_id]
    if not streams:
        selectors = f" name={stream_name!r} source_id={source_id!r}" if stream_name or source_id else ""
        raise RuntimeError("No matching 8-channel EEG stream found." + selectors
                           + " Start OpenBCI GUI LIVE and enable Networking > LSL > Time Series.")
    if len(streams) > 1:
        choices = "; ".join(
            f"name={s.name()!r}, source_id={s.source_id()!r}, uid={s.uid()!r}"
            for s in streams
        )
        raise RuntimeError("Multiple matching streams found: " + choices
                           + ". Select one with --stream-name or --source-id.")
    stream = streams[0]
    return stream


def connect_openbci_lsl(wait_time=5.0, expected_channels=EXPECTED_CHANNELS,
                        stream_name=None, source_id=None):
    """Resolve one explicitly selected eight-channel EEG stream."""
    stream = select_openbci_stream(list_openbci_lsl(wait_time, expected_channels),
                                   stream_name, source_id)
    sample_rate = float(stream.nominal_srate())
    if sample_rate <= 0:
        raise RuntimeError("The stream does not report a valid sampling rate.")
    return StreamInlet(stream, max_buflen=10), stream, sample_rate


UNIT_ALIASES = {
    "uv": "uV", "\u00b5v": "uV", "\u03bcv": "uV", "microvolt": "uV",
    "microvolts": "uV", "microvolts (uv)": "uV",
}


def normalize_uv_unit(value):
    """Normalize only explicit microvolt units; unknown is not a confirmation."""
    return UNIT_ALIASES.get(value.strip().lower()) if isinstance(value, str) else None
