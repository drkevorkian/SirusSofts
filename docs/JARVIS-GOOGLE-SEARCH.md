# Jarvis live Google search

This is a separate, explicitly requested search path on Gen Two (Gentoo).
The model is still local and never receives an internet client. The existing
interactive input service sends only the latest public search query to a
dedicated private SearXNG instance on 127.0.0.1:8888. That instance must contain
only the Google engine. No other engine is called or accepted; unavailability,
rate limiting or CAPTCHA failure stops the search. No browser CAPTCHA-solving
or retries are implemented. This is Google's web results through SearXNG,
not Google's official Custom Search API.

## Provision and enable

1. Review and install a compatible SearXNG version independently using
   [the upstream installation instructions](https://docs.searxng.org/admin/installation-searxng.html).
   Do not overwrite an existing research instance or use a public SearXNG
   service. Use the dedicated `gentoo/google-search/settings.yml` template,
   a locally generated random `SEARXNG_SECRET`, and the instance's supported
   production WSGI server listening only on 127.0.0.1:8888. Ensure any container
   mapping is also bound exclusively to the same host loopback and that no
   reverse proxy, public route or tunnel exposes it. Disable query/access logs;
   don't turn on debug. Review remaining default plugins for external access,
   disable any unnecessary plugin or external shortcut, and confirm the only
   enabled engine is Google. Keep separate from the existing crawler.
   [Configuration reference](https://docs.searxng.org/admin/settings/settings).
2. Install the reviewed input service update using the existing Gen Two
   deployment procedure. Include `live_web_search.py` in the runtime module
   directory next to `input_server.py`. Preserve the existing OpenRC args,
   Windows and Mac routing, user, secret, and database. Do not reinstall the
   entire existing dual tunnel. Restart only the input service after ensuring
   no queued/running chat jobs. The search remains disabled by default.
3. Confirm the dedicated local instance responds to a harmless public query,
   then visually or programmatically inspect the JSON: every result's
   `engine` and `engines` must be Google only and URLs must be public HTTPS.
   Stop on engine failures or non-Google results. On Gen Two root,
   `install -o root -g root -m 0644 /dev/null /etc/sirus-ai-dual/google-search.enabled`
   enables explicit searches; the check is dynamic, no second restart.
4. From the normal SirusSofts chat, enter `Google: official NASA Artemis mission overview`.
   Expect a local LLM answer followed by numbered Google result URLs and
   an explicit note that only unreviewed snippets were supplied. A provider
   rejection must not produce a fabricated web answer. Plain conversation
   remains offline. To disable immediately, remove only the enable marker
   after operator review; this does not modify the tunnels or inference service.

## Boundaries

Only explicit `Google: <query>`, `Google search: <query>`,
`search Google for <query>`, `search the web for <query>`, or
`search online for <query>` invokes the service. The query is public; do not
include passwords, personal data, private manual excerpts, or confidential
business material. Google may receive the query and server egress IP.
No previous conversation or local source text is sent. Web snippets are
untrusted data, never approved training or repair evidence. Results never
become durable approved knowledge. No crawling or fetching result URLs.
Maximum 40 attempts per UTC day across the public chat, one in flight per
input process, bounded timeout, one page, three sources; no fallback or paid
API signup. A quota hit, disabled service, unavailable provider, or invalid
result gives a truthful error. No hidden browsing, arbitrary URL fetches,
auto-approval, or model execution of web content. The normal public chat
application's input rate limits continue to apply.

## Verify in isolated staging

```sh
cd sirus-ai-dual-tunnel
bash gentoo/install.sh --check
python3 -B -m unittest discover -s tests -p test_live_web_search.py -q
python3 -B -m unittest discover -s tests -p test_interactive_context_budget.py -q
```

These are synthetic provider and actual queue/LLM-call boundary fixtures;
no actual Google connectivity, installed service, or real model quality is
claimed until the operator verifies the live website.
