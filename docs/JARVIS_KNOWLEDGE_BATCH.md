# Jarvis approved knowledge handoff: batch format

The current Admin → AI knowledge export still downloads a file. This adapter
does not add a network route or change how any installed service starts.

The CMS batch builder takes only reviewed knowledge from enabled profiles. It
finishes a bounded snapshot and prefixes a one-line manifest with its version,
UTF-8 byte length, record count and SHA-256. The payload remains JSONL. An empty
or oversized snapshot is rejected, not silently clipped. Limits are 3,000
references and 16 MiB of payload, matching the current Jarvis reader.

Use the Gen Two receiver only with an authenticated, separately authorized
producer over a private route, using deadlines and an ordered single publisher.
The checksum detects incomplete or damaged bytes; it is not sender verification.
Use a fixed, locally configured destination in a private directory owned by the
service. The receiver stages beside the destination, checks the entire payload
and validates it with the existing knowledge reader, then replaces the file
atomically. Any rejection before replacement leaves the current file intact.
Neither an HTTP success nor a queued upload is an activation receipt.

Next integration: replace the existing RAG button with a publish action; leave
LoRA and evaluation downloads alone. Bind each authenticated transfer and
acknowledgment to the approved snapshot and keep queued, rejected and activated
states distinct. Test the actual private route separately with synthetic
references before making it available on Gen Two.
