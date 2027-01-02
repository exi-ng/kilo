# XMPP over EXI 2 WebSocket connection client

For authenticated channel access, see the [Swarm MIX client](MIX.md).

This experiment answers one question. Can two peers negotiate a binary WebSocket
subprotocol, open an XMPP stream, exchange features and close cleanly?

The provisional token is **`xmpp-exi2`**. This is a local proposal for testing
before an Internet-Draft. [RFC 7395 §§3.1–3.3](https://www.rfc-editor.org/rfc/rfc7395.html#section-3.1)
defines the `xmpp` subprotocol with UTF-8 text messages. Here we keep its opening,
features and closing sequence and use binary messages carrying Kilo's EXI 2 preview.
An ordinary RFC 7395 endpoint won't negotiate this client.

## Run

From the checkout, with Python 3.11 or later, install the optional dependency in
your environment. The loopback tests use the same package.

```sh
python3 -m pip install 'aiohttp>=3.10,<4'
python3 -m kilo.xmpp ws://127.0.0.1:5280/xmpp --domain example.org
```

The second command needs a compatible endpoint. To exercise the CLI before
a server exists, run the tests below. They start a temporary loopback fixture.

```sh
python3 -m unittest discover tests -p test_xmpp.py -v
```

For a TLS endpoint with a separate XMPP service domain, for example:

```sh
python3 -m kilo.xmpp wss://gateway.example.org/xmpp --domain example.org \
    --origin https://chat.example.org --timeout 15
```

The URL selects the WebSocket endpoint and TLS hostname. `--domain` sets the
XMPP `to` attribute and expected server `from`. It defaults to the URL host.
Set `--origin` only if the endpoint expects it. The exchange timeout defaults
to 10 seconds. Use `ws://` for local tests and `wss://` with a trusted certificate
for remote tests. Kilo is experimental. Only connect to trusted test peers.

On success the client prints the server opening and features as XML to stdout
and exits zero after the closing exchange. Prefix spelling may change.
Diagnostics go to stderr. A rejected upgrade, missing protocol, unexpected
message, invalid opening, premature disconnect or timeout results in a nonzero exit.
The client sends no credentials and stops before SASL, resource binding or MIX.

## Wire agreement for the first server

See [Header and item bits](README.md#header-and-item-bits) for the fields
that make up the preview header `91` and document item `12`.

1. The client offers only `Sec-WebSocket-Protocol: xmpp-exi2`. The server
   selects that exact token in the HTTP 101 response. There is no text fallback.
2. Each direction has one EXI 2 preview stream. The first binary message in
   **each direction** starts with hex `91`, immediately followed by its document.
   There is no standalone version message, cookie or end marker.
3. Each WebSocket message contains one complete document item. Its octets are
   `12`, the body length in octets as an EXI Unsigned Integer (least significant
   7-bit group first, high bit indicates continuation), then the bit-packed
   grammar-0 body including zero padding. Use default options, XML 1.0 and fresh
   string tables for each document. No grammar declarations or fragments yet.
4. Message boundaries matter. WebSocket frame fragmentation is handled by
   aiohttp. The probe accepts messages up to 1 MiB and handles Ping/Pong at
   the WebSocket layer. It doesn't request WebSocket compression.
5. Exchange the five messages below, then complete the WebSocket closing
   handshake. The client initiates XMPP close after receiving features.

| Sender | Root | Example initial octets | Total bytes |
|---|---|---|---:|
| Client | `open` | `91 12 4c` | 79 |
| Server | `open` | `91 12 4f` | 82 |
| Server | `stream:features` | `12 69` | 107 |
| Client | `close` | `12 2b` | 45 |
| Server | `close` | `12 2b` | 45 |

[connection.json](tests/xmpp/connection.json) gives the XML and complete
hexadecimal WebSocket payload of each example. Decode the hex to bytes before
sending. The numbers above are specific to those examples.

Both framing elements are empty and use `urn:ietf:params:xml:ns:xmpp-framing`.
The server opening must include a nonempty `id`, `version="1.0"` and the matching
`from`. The features root uses `http://etherx.jabber.org/streams`. Its children
are displayed without choosing a mechanism. The fixture advertises PLAIN only
to exercise nested namespaces.

## Python API

```python
import asyncio
from kilo import write_xml
from kilo.xmpp import probe

opening, features = asyncio.run(probe("ws://127.0.0.1:5280/xmpp", "example.org"))
print(write_xml(features))
```

`probe` returns decoded events once the connection has closed. The test peer
replays fixed Kilo vectors. Independent server interoperability remains to be tested.

## Shared dictionaries

MIX offers experimental `xmpp-exi2-shared-v1` first. The probe and the
`xmpp-exi2` fallback retain the original profile above. A server must
implement both directions before selecting the new token.

Select this profile only when SCRAM-SHA-256 is available. PLAIN is
forbidden. Through SASL success inclusive, use fresh tables. The client
must verify the SCRAM server signature before switching. Immediately afterward
start two independent empty dictionaries per socket, one per direction.
Keep them across the XMPP restart. Each has two ordered lists, initially
empty. There is no reset message, timer or stanza counter.

1. Before each document start with default grammar-0 tables. Walk the name
   list oldest first, appending missing URIs and missing locals to their
   respective partitions. Insert each retained value oldest first into
   the global partition and its associated attribute's local partition.
   Use ordinary document-local grammar learning and discard all working
   tables after the item.
2. Learn only from completed jabber:client message, presence and iq roots.
   Visit start element and attribute names in wire order. Remember expanded
   names with local parts up to 64 Unicode code points in these namespaces
   (including the empty namespace).

       (empty)
       jabber:client
       urn:xmpp:mix:core:1
       urn:xmpp:ping
       urn:xmpp:receipts
       http://jabber.org/protocol/chatstates
       http://jabber.org/protocol/disco#items
       http://jabber.org/protocol/pubsub

3. In root attribute order remember only unqualified from, to and type
   values of 1–64 code points. Key by exact text, associating it with
   the most recent qualifying attribute name. Never learn body text,
   stanza IDs or nested attribute values.
4. For either list, remove any previous occurrence of the key, append
   the new entry and evict the oldest if over 256. Reconnect on decode
   failure or uncertain delivery. Never skip a document.

Treat routing metadata as shared within a direction. Any field can match
a seeded global value, so equal strings may affect encoded lengths. Use
the original profile where routing metadata must remain isolated.
