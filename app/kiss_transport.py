"""Conservative reconstruction of KISS streams without control bytes."""

from app.kiss_parser import FEND, FESC, TFEND, TFESC

VERSION = "0.1.0"


class InnerKISSParser:

    def __init__(self, max_frame_size=4096):
        if not isinstance(max_frame_size, int) or max_frame_size <= 0:
            raise ValueError("Invalid maximum frame size")

        self.max_frame_size = max_frame_size
        self.buffer = bytearray()
        self.inside = False
        self.escaped = False
        self.sources = []
        self.stats = {
            "complete": 0,
            "invalid_escape": 0,
            "oversized": 0,
            "discarded_bytes": 0,
            "incomplete": 0,
        }

    def reset_frame(self):
        self.buffer.clear()
        self.sources.clear()
        self.escaped = False
        self.inside = False

    def add_source(self, source):
        if not self.sources or self.sources[-1] != source:
            self.sources.append(source)

    def feed(self, data, source=None):
        if not isinstance(data, (bytes, bytearray, memoryview)):
            raise TypeError("Expected bytes-like transport chunk")

        output = []

        for value in data:

            if value == FEND:
                if self.inside and self.escaped:
                    self.stats["invalid_escape"] += 1

                elif self.inside and self.buffer:
                    self.add_source(source)

                    output.append({
                        "payload": bytes(self.buffer),
                        "sources": list(self.sources),
                    })

                    self.stats["complete"] += 1

                self.reset_frame()
                self.inside = True
                self.add_source(source)
                continue

            if not self.inside:
                self.stats["discarded_bytes"] += 1
                continue

            self.add_source(source)

            if self.escaped:
                if value == TFEND:
                    self.buffer.append(FEND)
                elif value == TFESC:
                    self.buffer.append(FESC)
                else:
                    self.stats["invalid_escape"] += 1
                    self.reset_frame()
                    continue

                self.escaped = False

            elif value == FESC:
                self.escaped = True

            else:
                self.buffer.append(value)

            if len(self.buffer) > self.max_frame_size:
                self.stats["oversized"] += 1
                self.reset_frame()

        return output

    def finish(self):
        if self.buffer or self.escaped:
            self.stats["incomplete"] += 1

        self.reset_frame()

        return dict(self.stats)


def reconstruct(messages):
    """Process chunks from exactly one decoder invocation."""

    parser = InnerKISSParser()
    recovered = []

    for index, message in enumerate(messages):
        meta = message.setdefault("metadata", {})

        meta["transport_analysis"] = {
            "version": VERSION,
            "status": "raw_transport_chunk",
            "chunk_index": index,
            "integrity_verified": False,
        }

        message["message_type"] = "transport_chunk"

        try:
            payload = bytes.fromhex(message["payload_hex"])
        except (KeyError, ValueError, TypeError):
            parser.finish()
            continue

        for frame in parser.feed(payload, source=index):
            sources = frame["sources"]

            if not sources:
                continue

            first = messages[sources[0]]
            last = messages[sources[-1]]

            packet = dict(last)
            packet["metadata"] = dict(last["metadata"])

            packet["payload_hex"] = frame["payload"].hex()
            packet["message_content"] = packet["payload_hex"]
            packet["message_type"] = "transport_packet_candidate"

            packet["metadata"]["transport_analysis"] = {
                "version": VERSION,
                "status": "complete_candidate",
                "transport": "KISS no control byte",
                "source_chunk_indices": sources,
                "source_chunks_hex": [
                    messages[i]["payload_hex"]
                    for i in sources
                ],
                "first_chunk_at": first.get("captured_at"),
                "last_chunk_at": last.get("captured_at"),
                "payload_bytes": len(frame["payload"]),
                "integrity_verified": False,
                "identity_verified": False,
            }

            recovered.append(packet)

    return recovered, parser.finish()
