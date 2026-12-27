# The fixctl website

One static page for `fix.xiaoxiaodong.ai`. No framework and no runtime dependency. It does not touch the Python package.

```sh
cd site
npm install
npm test                       # the demo against the recording
PREVIEW=1 npm run build        # writes dist/ with the languages that are ready
PREVIEW=1 npm run check        # content, facts, links, hreflang, sitemap
npm run test:browser           # needs Google Chrome: the demo, keyboard, overflow, accessibility
npm run dev                    # http://localhost:4480, stop it when you are done
```

## Where things are

| Path | What |
| --- | --- |
| `content/en.json` | Every sentence on the page. The other files in `content/` are translations of it. |
| `scripts/record.py`, `src/recording.json` | A real run of fixctl. All output, files and commit ids on the page come from it. |
| `src/facts.js` | Commands, and what the page takes from the recording and from `fixctl/decision.py`. |
| `src/demo.js` | The demo: which recorded state follows which. Pure functions. |
| `src/template.js`, `src/site.css`, `src/app.js` | The page. The grid of lines and the five type sizes are described at the top of `site.css`. |
| `public/fonts/` | Funnel Display and Funnel Sans, variable, Latin subset, with their license (SIL OFL 1.1). |
| `public/xxd/` | A copy of [XXD UI Kit](https://ui.xiaoxiaodong.ai). Update it with `XXD_UI_KIT=<checkout> npm run sync-ui`, don't edit it. |

The UI Kit files keep their own license, PolyForm Noncommercial 1.0.0 (`public/xxd/LICENSE`). They are not covered by the MIT license of this repository.

## Fonts

Headings are Funnel Display, text is Funnel Sans. Both files are served from this site, 34 KB together. They are the unchanged Latin subsets of the Fontsource packages 6.0.0. The complete fonts have Latin letters only, no Cyrillic, Chinese, Japanese or Korean. When the other languages get this design:

| Language | Font |
| --- | --- |
| German, French, Spanish, Portuguese | The same two files. The capital ẞ and the narrow no-break space aren't in them and come from the system font. |
| Russian | [Onest](https://fonts.google.com/specimen/Onest) for headings and text, self-hosted, Cyrillic and Latin. It is under the OFL too. |
| Chinese, Japanese, Korean | The system font of the reader, because a self-hosted one weighs megabytes: PingFang SC or TC, Hiragino Sans, Apple SD Gothic Neo, then Microsoft YaHei or JhengHei, Yu Gothic, Malgun Gothic, then Noto Sans CJK. Put Funnel Sans in front for the Latin words. |

## Languages

Simplified Chinese is at `/`, the others at `/en/`, `/zh-hant/`, `/ja/`, `/ko/`, `/de/`, `/fr/`, `/es/`, `/pt/` and `/ru/`. `x-default` is English. Visitors whose browser prefers another language get a small link to it. Nobody is redirected.

English is the source. A translation counts as ready when it has exactly the same keys as `en.json`. A preview build leaves the others out, says so at the top of the page and sends `/` to `/en/`. A production build stops until all ten are ready. **At the moment only English is.** The other nine files still belong to the previous design.

`node scripts/translate.mjs de fr` asks a Gemini model through the `agy` command line tool, using `l10n/brief.md`. Then run `npm run check`, build, and look at the pages. Changed titles or record labels also need new share images: `npm run og`.

## The recording

`npm run record` creates a repository with two files in a temporary folder, runs the fixctl source of this checkout in it, offline, and writes every answer to `src/recording.json`. That includes the refusals, the evidence files and the text of the draft pull request. Only temporary paths are replaced. The reviewer is a small script in `record.py`, and the page says so. The page shows five fields of the JSON output and changes no values.

The recording stores a hash of the Python source. `npm run check` fails when `fixctl/` has changed since, so record again after changing it.

## Publishing

It is a static site on Cloudflare Workers.

- `npm run preview` builds with `noindex` and deploys to a `workers.dev` address. It cannot touch the domain.
- `npm run release` tests, builds, checks and deploys with `wrangler.production.jsonc`. The first release creates the DNS record and the certificate for `fix.xiaoxiaodong.ai`. It needs `wrangler login` with access to the account that owns the `xiaoxiaodong.ai` zone.

To undo a release, run `npx wrangler rollback --config wrangler.production.jsonc`, or remove the custom domain from the Worker to take the site offline.
