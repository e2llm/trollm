"""Small writer for the public Perfetto Trace/TrackEvent wire format.

Fields are sourced from trace_packet.proto and track_event/*.proto in Perfetto.
The writer uses absolute timestamps, inline strings and no incremental state.
"""

from struct import pack


def varint(value):
    output = bytearray()
    while value > 127:
        output.append((value & 127) | 128)
        value >>= 7
    output.append(value)
    return bytes(output)


def integer(field, value):
    return varint(field << 3) + varint(value)


def blob(field, body):
    return varint(field << 3 | 2) + varint(len(body)) + body


def string(field, value):
    return blob(field, value.encode())


def annotation(name, value):
    prefix = string(10, name)
    if isinstance(value, bool):
        return prefix + integer(2, int(value))
    if isinstance(value, int):
        return prefix + integer(3, value)
    return prefix + string(6, value)


class Trace:
    def __init__(self, clock_id):
        self.clock_id = clock_id
        self.descriptors = []
        self.events = []

    def track(self, name, *, parent=None, unit=None):
        track = len(self.descriptors) + 1
        descriptor = integer(1, track) + string(2, name)
        if parent is not None:
            descriptor += integer(5, parent)
        if unit is not None:
            descriptor += blob(8, string(6, unit))
        self.descriptors.append(blob(1, blob(60, descriptor)))
        return track

    def clock_sample(self, sample):
        snapshot = integer(2, self.clock_id)
        for clock, ns in ((self.clock_id, sample["clockSampleNs"]), (1, sample["wallTimeMs"] * 1_000_000)):
            snapshot += blob(1, integer(1, clock) + integer(2, ns))
        self.events.append((sample["clockSampleNs"], blob(1, blob(6, snapshot))))

    def event(self, track, timestamp, kind, *, name=None, args=None, value=None,
              flows=(), terminate=None):
        event = integer(9, kind) + integer(11, track)
        if name is not None:
            event += string(23, name)
        if args:
            event += b"".join(blob(4, annotation(k, v)) for k, v in args.items() if v is not None)
        if value is not None:
            event += varint(44 << 3 | 1) + pack("<d", value)
        # TrackEvent.flow_ids and terminating_flow_ids are repeated fixed64.
        if flows:
            event += b"".join(varint(47 << 3 | 1) + pack("<Q", flow_id) for flow_id in flows)
        if terminate is not None:
            event += varint(48 << 3 | 1) + pack("<Q", terminate)
        packet = integer(8, timestamp) + integer(10, 1) + integer(58, self.clock_id) + blob(11, event)
        self.events.append((timestamp, blob(1, packet)))

    def write(self, stream):
        stream.writelines(self.descriptors)
        # For a single track preserve close/open order when timestamps tie.
        for _, packet in sorted(self.events, key=lambda item: item[0]):
            stream.write(packet)
