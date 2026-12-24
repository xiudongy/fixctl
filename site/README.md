# The fixctl website

One static page in ten languages, for `fix.xiaoxiaodong.ai`. No framework and no runtime dependency. It does not touch the Python package.

```sh
cd site
npm install
npm test              # the rules behind the demo
npm run build         # writes dist/
npm run check         # content, facts, links, hreflang, sitemap
npm run test:browser  # needs Google Chrome: the demo, keyboard, overflow, accessibility
npm run dev           # http://localhost:4480, stop it when you are done
```

## Where things are

| Path | What |
| --- | --- |
| `content/en.json` | Every sentence on the page. The other files in `content/` are translations of it. |
| `src/facts.js` | Commands, output and error messages. Never translated. `npm run check` looks them up in the Python source. |
| `src/bench.js` | The demo. Pure functions that ask the same questions in the same order as `decide()` in `fixctl/decision.py`. |
| `src/template.js`, `src/site.css`, `src/app.js` | The page. |
| `public/xxd/` | A copy of [XXD UI Kit](https://ui.xiaoxiaodong.ai). Update it with `XXD_UI_KIT=<checkout> npm run sync-ui`, don't edit it. |

The UI Kit files keep their own license, PolyForm Noncommercial 1.0.0 (`public/xxd/LICENSE`). They are not covered by the MIT license of this repository.

## Languages

Simplified Chinese is at `/`, the others at `/en/`, `/zh-hant/`, `/ja/`, `/ko/`, `/de/`, `/fr/`, `/es/`, `/pt/` and `/ru/`. `x-default` is English. Visitors whose browser prefers another language get a small link to it. Nobody is redirected.

English is the source. After changing it, translate the same strings again. `node scripts/translate.mjs de fr` asks a Gemini model through the `agy` command line tool, using `l10n/brief.md`. Then run `npm run check`, build, and look at the pages. Titles or slip texts that changed also need new share images: `npm run og`.

## The recording

The terminal section shows a real run, made offline at commit `671bc8d` in a new repository with two files. `calc.py` returned `a - b`. The probe is the example from [the evidence contract](../docs/TECH-DESIGN.md#example-probe). `fixctl.reviewer` pointed to a small script that calls `add(10, 4)`, approves on 14 and requests changes otherwise. The page leaves out fields of the JSON output and changes no values. Record it again when the output of `verify`, `next` or `publish` changes.

## Publishing

It is a static site on Cloudflare Workers.

- `npm run preview` builds with `noindex` and deploys to a `workers.dev` address. It cannot touch the domain.
- `npm run release` tests, builds, checks and deploys with `wrangler.production.jsonc`. The first release creates the DNS record and the certificate for `fix.xiaoxiaodong.ai`. It needs `wrangler login` with access to the account that owns the `xiaoxiaodong.ai` zone.

To undo a release, run `npx wrangler rollback --config wrangler.production.jsonc`, or remove the custom domain from the Worker to take the site offline.
