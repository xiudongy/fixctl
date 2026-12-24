# Translation brief: the fixctl website

You translate the website of **fixctl** from English into one target language. The site is one page. Its readers are people who have heard an AI say "it's fixed" and found out it wasn't. Some write code, many don't.

## What fixctl does (so you translate meaning, not words)
An AI agent fixes a bug. fixctl refuses to believe it without evidence: the bug is reproduced on the old code by a check, the same check passes on the fix, and an independent reviewer who didn't write the fix approves that exact version. A new commit makes the approval void. It ends at a draft pull request and never merges.

## Voice
- Dry, warm, a little mischievous. A friend who has been let down by "it's fixed" too often and now asks to see the receipt. Never salesy, never cute for its own sake, never lecturing.
- Write it the way a good native copywriter would have written it in the first place. Rebuild sentences freely. Keep the facts, the joke and the rhythm. Short stays short.
- The headline is a two-line exchange: `hero.claim` is what the AI says, in quotation marks, `hero.ask` is the raised eyebrow. Find what people really say in your language. It must be short.
- `toy.said` is an AI chat assistant that is over-confident and over-apologetic. People should recognise it and smile.
- `life.items`: everyday situations. If one doesn't sound natural in your culture, adjust its wording but keep the logic of `rule`.
- `lost.title` is again a confident claim in quotation marks, `lost.text` the dry answer.
- Use your language's own quotation marks. No em dashes (—).
- Gender: don't assume anyone's gender. Restructure when needed.

## Meaning that must survive
- "check" is the test script that shows the bug. Use one plain word for it everywhere. "slip" (`slip`, "ask to see the slip", "watch the slip") is the evidence slip on the page, like a receipt. `slip.title` is the name printed on it: call it the same thing in `slip.title`, `bench.say.publish` and `start.end`, so readers know which card is meant. "approved / void" are rubber stamps: one or two words, as short as on a real stamp.
- "No longer counts", "void": the approval is invalid because the code changed. The proof that the bug was real stays valid.
- "It fails, and that's good news": the check fails on the broken code, as it should.
- `cmds.items`, `limits`, `start.need` are facts. Be exact: draft pull request, independent reviewer, "never merges", "not a sandbox".
- Buttons (`bench.do`, `toy.check`, `toy.again`, `toy.ask`, `hero.cta`) say what the next click does. Keep them short: at most about 34 characters, or 16 in Chinese, Japanese and Korean.
- `slip.old`, `slip.new`, `slip.fail`, `slip.pass` are glued together as "old code: 2 + 3 = −1 · fail". `slip.for` is followed by a version id. `foot.kit` is followed by the name "XXD UI Kit". `nav.hint` tells a visitor, in your language, that the page is available in your language.
- `meta.title` at most 60 characters and starts with "fixctl · ". `meta.description` at most 160 characters, or 90 in Chinese, Japanese and Korean.

## Never change
- JSON keys, structure, number and order of items.
- Anything inside backticks, and placeholders such as `{got}`, `{a}`, `{want}`. Every one in the English string appears in yours exactly once.
- fixctl, Codex, Claude, Antigravity, GitHub, Git, Bash, Python, macOS, Linux, uv, MIT, pull request (use the usual local form if developers have one).
- Numbers and sums: 2 + 3, 5, 468.

## Output
Only the complete JSON object. No code fence, no comments. Escape double quotes inside strings, or better, use typographic quotation marks.
