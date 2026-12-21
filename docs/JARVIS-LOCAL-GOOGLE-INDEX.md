# Jarvis local Google-result engine

This is a separate, local-only search index over public Google results that an
operator opened normally and manually saved. It is not Google live search and
does not access or scrape Google's servers, solve CAPTCHAs, circumvent blocks,
call a third-party provider or require a paid search account. The previous live
SearXNG path remains off if Google blocks it.

## Import Google result snapshots

1. In your normal browser, open the desired Google search. Choose "Save page
   as", HTML-only, and save the result to a local file. Avoid saving a private
   or personalized search. The reader supports recognized English organic
   result cards in the saved results area. If Google changes the markup or
   usable organic snippets are absent, it stops; no automatic workaround.
2. Run the operator-only preview on the private Gen Two server:
   ```
   python3 -B /opt/sirus-ai-dual/gentoo/local_google_index.py /path/to/saved-results.html
   ```
   The preview contains only recognized organic public HTTPS links, titles,
   and snippets; it makes no index change. Examine it, including query
   parameters, and do not apply if it contains private or sponsored material.
   Sponsored containers, ad labels, known ad-click URLs, ambiguous markup,
   non-HTTPS and literal private addresses are refused or omitted. This is
   best-effort structural recognition, not proof of Google's labeling.
3. As the dedicated Jarvis service user, apply the exact same reviewed file
   with `--apply`. Use a private, service-user-accessible file, not a public
   uploads directory. This stores public title/snippet/URL plus the UTC import
   date, not the original query, cookies, or the complete HTML document.
   No document content is promoted to approved training or manuals.
4. For an operator-reviewed JSON import, use `--json` with this shape and
   inspect before applying:
   ```json
   {"source":"operator-reviewed-google-snapshot","results":[{"url":"https://example.edu/cs","title":"Example programming course","snippet":"Public C++ course material","organic":true}]}
   ```
   The operator's organic and source declarations are not independent Google
   verification. No private data, sponsored results or actual credentials.

## Local search

```
python3 -B /opt/sirus-ai-dual/gentoo/local_google_index.py --query 'how to program C++' --limit 25
```

Literal stemmed relevant terms, common stopword handling and C++/C# disambiguation
avoid interpreting untrusted FTS syntax. Results rank relevant .edu, international .edu country-code domains and
academic .ac country-code domains ahead of relevant curated sources (including
Microsoft, Google Developers, Codecademy and W3Schools); other public
commercial results are still retained and searchable. Domain category is
not proof of accuracy. Rank is followed by BM25 relevance within the tier,
then import date and URL. Up to 10,000 indexed links; no silent deletion.
Saved dates are import dates, not verified publication dates.

## Enable in normal Jarvis chat

Install the reviewed local index and live search adapter alongside the
actual deployed input reader in its existing runtime directory. Preserve
the OpenRC arguments, existing Windows-first routing and local approved
manuals. Keep the prior `/etc/sirus-ai-dual/google-search.enabled` live
marker absent. Only after a verified local import, create the separate
root-owned `/etc/sirus-ai-dual/google-local-index.enabled` marker, mode
0644. The explicit search command `Google: <question>` then uses the
local index only; simultaneous local and live markers are refused.
Regular conversation remains local and unchanged. Jarvis takes up to three
ranked relevant results into its context, labels the answer and sources
as locally imported snapshots, includes import dates, and refuses to
invent results for uncaptured queries. Operator CLI can display up to 50
ranked results. No network calls are made in local mode.

There is no autonomous live Google searching when Google declines automated
access. An independent crawler could separately index public websites that
permit its access, but that would not be querying Google's index.

## Testing

Run the exact input-service local tests and `test_local_google_index.py`
with a disposable SQLite database on a system Python with FTS5. Synthetic
organic/ad cards, saved outbound links, explicit organic JSON approval,
academic priority, retained commercial sources, repeat import, local query,
literal C++ filtering and no-network marker tests. Native Google page
variation and deployed input-service acceptance remain separate.

## Query intent and sourced links

Informational questions such as "how to program C++" do not return Amazon
retail URLs or clearly book-centric catalog/edition results. They remain in
the local index, and are eligible for explicit product or book searches.
For example, "how to program C++ books" permits relevant book results and
prioritizes captured Amazon retail results when available. Never fabricate
an Amazon listing if none was captured. Domain classification is based on
exact retail domains, not the presence of the word Amazon in arbitrary
URLs. Legitimate instructional PDFs and other public commercial resources
remain eligible. Filtering happens before the top-result limit, so an
irrelevant marketplace result cannot crowd out a tutorial. The local
model's explicit-search answer cannot emit clickable URLs outside the
exact selected evidence URLs; unverified links are omitted. Ordinary
non-search conversations keep their existing behavior.
