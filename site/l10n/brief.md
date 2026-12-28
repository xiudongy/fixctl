# Translation brief: the fixctl website

You translate the website of **fixctl** from English into one target language. The site is one page. Most readers are software engineers who will notice a wrong term. The others have used an AI agent and heard "it's fixed" when it wasn't. Both must be able to follow the page.

## What fixctl does (so you translate meaning, not words)
A command-line tool for bug fixes written by AI agents. A script, the probe, shows the bug on the old code (base commit). The same probe and the project's tests have to pass on the fix. An independent reviewer who didn't write the fix approves that exact commit and evidence. A new commit makes the approval outdated. It ends at a draft pull request and never merges.

## Voice
- Exact first, then warm. Short, calm sentences, the way a good engineer explains something to a colleague. No slogans, no jokes at the reader's expense, no sales talk.
- Write it the way a good native technical writer would have written it. Rebuild sentences freely, keep the facts. Short stays short.
- Use the terms developers in your language really use for commit, probe, pull request, draft, worktree, hash. Keep the English word where they do.
- Use your language's own quotation marks. No em dashes (—), except in Russian where grammar needs one.
- Gender: don't assume anyone's gender. Restructure when needed.

## Meaning that must survive
- "probe" is the script that shows the bug. Use one word for it everywhere. "measure" means running it on a commit.
- "Outdated" (`record.outdated`): the evidence is real but belongs to an earlier commit. It is not "wrong" or "expired after some time".
- The proof that the bug exists stays valid after a new commit. Only the evidence about the fix is outdated.
- `how`, `compare`, `files`, `rule`, `start`, `faq` are facts. Be exact and don't make them stronger: draft pull request, independent reviewer, "never merges", "isn’t a sandbox".
- `nav.hint` and `nav.hintGo` are shown to a visitor whose browser is set to your language while they read another one. The link leads to the page in your language. Name your own language, never English: German says “auf Deutsch”, not “auf Englisch”.
- The frozen probe can’t be changed quietly. It can be replaced by starting over, and then the old proof and approval no longer count. Never write that nobody can change it.
- `how.notes.0`: the proof of the bug stays valid when the fix changes. Don’t add “no matter how” or “always”.
- In Chinese, the headings and leads (`title`, `hero.sub`, `lead`, `end.text`, `start.need`) are only broken at punctuation and spaces. Use a comma or other words when a stretch is longer than 14 characters, or 10 in a title. Latin letters count half.
- Buttons (`demo.do`, `demo.cheat`, `hero.install`) say what the next click does. At most about 30 characters, or 14 in Chinese, Japanese and Korean.
- `how.steps`, `how.notes` and `compare` sit in narrow cells. Stay as short as the English.
- `meta.title` at most 60 characters and starts with "fixctl · ". `meta.description` at most 160 characters, or 90 in Chinese, Japanese and Korean.

## Never change
- JSON keys, structure, number and order of items.
- Anything inside backticks, and placeholders such as `{sha}` and `{task}`. Every one in the English string appears in yours exactly once.
- fixctl, Codex, Claude, Antigravity, GitHub, Git, Bash, Python, macOS, Linux, uv, MIT, pull request (use the usual local form if developers have one).
- Numbers: 50, 100, 101, 468. File names, and the task names in `rule.tasks[].t`.

## Output
Only the complete JSON object. No code fence, no comments. Escape double quotes inside strings, or better, use typographic quotation marks.
