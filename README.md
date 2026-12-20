# batchd

One request in, N requests out. Post a file that holds many HTTP requests, each
aimed at its own URL. batchd runs them all at once and streams every result back
the moment it finishes.

It is a single Python file with no dependencies, built for a trusted network
(plain HTTP, for example over a VPN). The batch format is `multipart/batch`, as
sketched in [Batched REST](https://gist.github.com/pimterry/7e5fbc1a2a89b68a1bcf55bab40ec07c)
and [draft-snell-http-batch](https://datatracker.ietf.org/doc/draft-snell-http-batch/history/),
with one change: every part names its own host, using a full URL in the request line.

## Run

    python3 batchd.py --host 10.0.0.2 --port 8080

Bind it to your VPN address. Anyone who can reach the port can make batchd call
anything that batchd can reach.

Options: `--timeout` (seconds per upstream call, default 10), `--max-parallel`
(default 32), `--max-body` (largest batch in bytes, default 10 MB).

## The batch file

Each part is one HTTP request with a full URL and a unique name in `Content-Id`:

    --b1
    Content-Type: application/http
    Content-Id: charge

    POST http://10.0.0.9/charge HTTP/1.1
    Content-Type: application/json

    {"user": 42, "amount": 500}
    --b1
    Content-Type: application/http
    Content-Id: users

    GET http://10.0.0.5/users/42 HTTP/1.1

    --b1--

Post it with plain curl. `-N` makes curl print each part as it arrives:

    curl -N --data-binary @example.batch \
         -H "Content-Type: multipart/batch; boundary=b1" http://10.0.0.2:8080/

The response is `multipart/batch`. Each part carries `In-Reply-To: <name>` and the
upstream's full HTTP response, in the order the requests finish. An upstream that
cannot be reached becomes a `502` part; the rest of the batch carries on.

A batch the engine cannot read (no names, duplicate names, a relative URL, a
non-`http://` URL) is rejected as a whole with `400` before anything runs.

## Progress while it runs

`batchcurl.sh` wraps curl and prints one line per finished request:

    $ ./batchcurl.sh -e http://127.0.0.1:8080/ example.batch
      0.01s  charge         200 OK
      0.06s  ping           200 OK
      0.61s  users          200 OK
      2.01s  stock          200 OK
    all done: 4 parts in 2.02s

`-r FILE` also saves the raw response.

## Try it

`toyserver.py` runs two servers (ports 9001 and 9002) with `/fast`, `/medium`,
`/slow`, `/delay/<seconds>` and `/echo`. `test_batchd.py` starts them, and batchd,
if they are not already running, then drives everything through curl:

    python3 test_batchd.py -v

## Not in it (yet)

- No TLS, no authentication, no allowlist: the network is the trust boundary.
- Upstream timeouts apply per socket operation, not to a whole request.
- Each upstream response is read in full before its part is sent.
- Results cannot be fetched again after the connection drops.

## License

MIT, see `LICENSE`.

