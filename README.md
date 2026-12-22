# agency-whats-what

Weekly digests of what federal offices put out, one topic per settings file:

- **OMB what's what** (`config/omb.yaml`)
- **FAR overhaul and acquisition rules** (`config/acquisition.yaml`): the Revolutionary FAR Overhaul first, then other
  acquisition documents

Claude picks the passages that matter and writes a headline for each story. The digest prints those headlines, document
links and quotes, with no summaries; the email adds one-sentence summaries. A script then checks that each quote is in the original text, on the page cited.
It doesn't check that the right passages were picked, so read the source. Unofficial; not affiliated with any agency.

The text of the PDFs is on Hugging Face:
[omb-far-overhaul-documents](https://huggingface.co/datasets/abigailhaddad/omb-far-overhaul-documents).

The design follows [opm-whats-what](https://github.com/abigailhaddad/opm-whats-what).

## Sources

### OMB

| Source | Collected from | Read or listed |
|---|---|---|
| Statements of Administration Policy | whitehouse.gov/omb | read |
| Memoranda, bulletins | whitehouse.gov/omb (files also checked for replacement) | read |
| Circulars, Compliance Supplement | whitehouse.gov/omb (files also checked for replacement) | listed |
| Supplementals, amendments and rescissions; reports to Congress | whitehouse.gov/omb | read |
| OMB news (first page of the listing) | whitehouse.gov/omb/news | read |
| Federal Register (OMB and OFPP), without Paperwork Reduction Act notices | federalregister.gov API | read; routine titles listed |

### FAR overhaul

| Source | Collected from | Read or listed |
|---|---|---|
| Model deviation text, one page per FAR part | acquisition.gov FAR part deviation guide | listed |
| Agency class deviation files, by agency and FAR part | the same guide | listed |
| Guides and policy files (FAR Companion, buying guide, searchable text, FAR Council guidance, GSA's GSAR memo) | acquisition.gov overhaul, policy and GSAR pages | read |
| FAQs, "You Said, We Did", GSAR overhaul page | acquisition.gov | listed |
| CAAC letters | acquisition.gov/caac-letters | read |
| FAR Council and GSAR rules, with open comment periods | federalregister.gov API (GSA, OFPP, FAR System) | read; routine titles listed |
| OMB memoranda and news whose titles mention acquisition | whitehouse.gov/omb | read |
| Acquisition.gov updates | acquisition.gov/rss.xml | read |

### Other acquisition sources (below the overhaul in the digest)

| Source | Read or listed |
|---|---|
| GSA acquisition letters and class deviations | read |
| GSA news releases (first page of the listing) | read |
| FedRAMP notices (RSS) | read |
| FedRAMP changelog (RSS) | listed |
| GSA Inspector General news and reports (RSS) | listed |
| GSA's other Federal Register documents | read; routine titles listed |

### Not covered

| Left out | Why |
|---|---|
| Practitioner albums | training modules that render in JavaScript; a change inside one can't be checked reliably |
| What changed inside a replaced file or page | comparing versions reliably isn't built; it is listed as replaced, with the link |
| Deviation links that are broken on acquisition.gov | listed and counted, but they can't be checked for replacement |
| Files removed from a source | counted in the collect report, not shown to readers |
| Older pages of the OMB and GSA news listings | only the first page is read each week |
| Buying guides not linked from the overhaul pages | nothing else to enumerate them from |
| whitehouse.gov's JSON API | answers 403; not worked around |
| Apportionments, OIRA meetings, SF-133, Paperwork Reduction Act (OMB topic) | covered elsewhere |

Titles are filtered in two places (PRA notices for OMB; OMB memoranda and news for the acquisition topic). The number
dropped each run is in `data/<topic>/collect_report.json`.

## How it works

A GitHub Action runs each topic on Monday mornings.

1. `collect.py` lists the sources into `data/<topic>/items.json`. The first run of a source is its baseline; those items
   are never reported, except ones dated on or after `new_since` in the settings file. Watched files and pages are
   hashed, so a replacement at the same address is reported. A source that fails, lists nothing, or lists far less
   than before is an error.
2. `triage.py` decides what is read and what is listed with a link. Old items first seen now are set aside and named at
   the bottom of the digest.
3. `weekly.py` sends full texts to Claude Sonnet 5.5 in one batch with a cost cap, then Claude Opus 5.5 groups the
   findings into stories.
4. `verify.py` checks each quote against the text and page and rejects table rows; `confirm.py` checks it again against a
   second extraction, retries a failure once, then leaves it out and says so. `claims.py` has a second model check each
   headline against its documents: one rewrite, then the document's own title. A change not yet in effect gives its
   date.
5. `audit.py` re-fetches the sources and rechecks every quote, with a proof file in `digests/<topic>/proof/`.
6. The digest goes in `digests/<topic>/`; `site.yml` publishes it and an RSS feed, and `email.yml` (separate) sends the
   headlines, summaries and links through [topic-mail](https://github.com/abigailhaddad/topic-mail).
7. On the website and in the email, agency class deviations are grouped by agency, with a sentence on what each memo
   says it changes (`deviations.py`, `summarize.py`). Code checks the sentence against exact quotes from the memo; one that keeps failing is listed as
   not summarized. Only the memo is used: attached regulation text doesn't say what is new in it, and extracted text
   loses the strikethrough that marks deletions.
   When an agency replaces a file and its memo doesn't say what changed (DoD's never does), `compare_versions.py`
   compares it with the earlier version kept on Hugging Face. The sentence must quote the versions, and a second model
   call tries to disprove it. Files with strikethrough are not compared.
8. `pdf-text.yml` (separate) adds the text of new and replaced PDFs to the Hugging Face table (`pdf_text.py`). It uses
   each PDF's own text, and OCR only for pages where that is missing or scrambled.

**Held** (nothing published or marked reported): a source couldn't be collected, a model call failed, the cost cap would
leave documents unread, more than half of documents or quotes failed, or a check broke. One document that can't be
fetched, that the model declines or that is too long is listed with its link and the reason.

Digests are never edited by hand: change the rule and regenerate (`weekly.py --from-json`).

## Running

```
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/python -m pytest
.venv/bin/python src/collect.py --topic omb          # free
ANTHROPIC_API_KEY=... .venv/bin/python src/weekly.py --topic omb --dry-run   # token count and cost; submits nothing
.venv/bin/python src/audit.py --topic omb digests/omb/<date>.json
.venv/bin/python src/newsletter.py --topic omb <date> --out out               # dry run; sends nothing
```

`summarize_batch.py` summarizes every deviation file at batch prices with a cost cap (`--estimate` prices it first).
It is run by hand, and its output is not published.

The first collection of the acquisition topic downloads every deviation file once to hash it; later runs ask the server
whether each file changed.

## License

MIT (see `LICENSE`). Quoted source material comes from U.S. government publications.
