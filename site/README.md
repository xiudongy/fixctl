# The fixctl website

One static page for `fix.xiaoxiaodong.ai`. No framework and no runtime dependency. It does not touch the Python package.

```sh
cd site
npm install
npm test                       # the demo against the recording
npm run build                  # writes dist/. PREVIEW=1 adds noindex
npm run check                  # content, facts, links, hreflang, sitemap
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
| `public/fonts/` | Funnel Display, Funnel Sans and Onest, variable subsets, with their licenses (SIL OFL 1.1). |
| `public/xxd/` | A copy of [XXD UI Kit](https://ui.xiaoxiaodong.ai). Update it with `XXD_UI_KIT=<checkout> npm run sync-ui`, don't edit it. |

The UI Kit files keep their own license, PolyForm Noncommercial 1.0.0 (`public/xxd/LICENSE`). They are not covered by the MIT license of this repository.

## Fonts

| Language | Font |
| --- | --- |
| English, German, French, Spanish, Portuguese | Funnel Display for headings, Funnel Sans for text. 34 KB together. The narrow no-break space and the capital ẞ aren't in them and come from the system font. |
| Russian | Onest for headings and text, Cyrillic and Latin. 52 KB together. |
| Chinese, Japanese, Korean | The reader's system font, because a self-hosted one weighs megabytes. |

The files are unchanged subsets from the Fontsource packages (Funnel 6.0.0, Onest 6.0.1) and are served from this site. A page loads only the fonts of its own language.

## Languages

Simplified Chinese is at `/`, the others at `/en/`, `/zh-hant/`, `/ja/`, `/ko/`, `/de/`, `/fr/`, `/es/`, `/pt/` and `/ru/`. `x-default` is English. Visitors whose browser prefers another language get a small link to it. Nobody is redirected.

English is the source. Every translation has exactly the same keys as `en.json`, and the build stops when one doesn't. So when you change `en.json`, change the other nine too.

`scripts/translate.mjs` asks a Gemini model through the `agy` command line tool. It uses `l10n/brief.md` and the word list in `l10n/terms/`:

```sh
node scripts/translate.mjs terms de       # decide the words, writes l10n/terms/de.json
node scripts/translate.mjs headline de    # ideas for the headline, put the chosen one into that file
node scripts/translate.mjs translate de   # writes content/de.json
node scripts/translate.mjs review de      # second reading against the English, corrects content/de.json
```

Then run `npm run build`, `npm run check` and look at the pages. Changed titles or record labels also need new share images: `npm run og`.

## The recording

`npm run record` creates a repository with two files in a temporary folder, runs the fixctl source of this checkout in it, offline, and writes every answer to `src/recording.json`. That includes the refusals, the evidence files and the text of the draft pull request. Only temporary paths are replaced. The reviewer is a small script in `record.py`, and the page says so. The page shows five fields of the JSON output and changes no values.

The recording stores a hash of the Python source. `npm run check` fails when `fixctl/` has changed since, so record again after changing it.

## Publishing

It is a static site on Cloudflare Workers.

- `npm run preview` builds with `noindex` and deploys to a `workers.dev` address. It cannot touch the domain.
- `npm run release` tests, builds, checks and deploys with `wrangler.production.jsonc`. The first release creates the DNS record and the certificate for `fix.xiaoxiaodong.ai`. It needs `wrangler login` with access to the account that owns the `xiaoxiaodong.ai` zone.

To undo a release, run `npx wrangler rollback --config wrangler.production.jsonc`, or remove the custom domain from the Worker to take the site offline.
