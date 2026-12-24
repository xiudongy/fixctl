// The workflow diagram for wide screens, drawn at build time. Narrow screens get the list below it instead.
const W = 1152, LABEL = 116, COL = 174, BOX = 158, LANES = { you: 0, reviewer: 88, fixctl: 176, agent: 356 }, H = 452;
const x = (i) => LABEL + i * COL;

/** SVG text doesn't wrap, so break it by an average letter width. */
function lines(text, width, letter) {
  const out = [""];
  for (const word of text.split(" ")) (out.at(-1) + word).length * letter > width && out.at(-1) ? out.push(word) : (out[out.length - 1] = `${out.at(-1)} ${word}`.trim());
  return out;
}

export function diagram(how, commands, esc) {
  const text = (cls, px, py, rows, step = 18) => `<text class="${cls}" x="${px}" y="${py}">${rows.map((r, i) => `<tspan x="${px}" dy="${i ? step : 0}">${esc(r)}</tspan>`).join("")}</text>`;
  const node = (lane, i, words) => `<rect class="f-node" x="${x(i)}" y="${LANES[lane] + 8}" width="${BOX}" height="56"/>${(() => { const l = lines(words, BOX - 20, 6.6); return text("f-text", x(i) + 12, LANES[lane] + (l.length > 1 ? 32 : 41), l); })()}`;
  const arrow = (d, cls = "") => `<path class="f-line ${cls}" d="${d}" marker-end="url(#tip)"/>`;
  const mid = (i) => x(i) + BOX / 2, band = LANES.fixctl;
  const label = (lane, y) => text("f-lane", 0, y, lines(how.lanes[lane], LABEL - 20, 6.8));
  const steps = how.steps.map((s, i) => `<rect class="f-step" x="${x(i)}" y="${band + 12}" width="${BOX}" height="148"/>${text("f-name", x(i) + 12, band + 38, [s.name])}${text("f-text", x(i) + 12, band + 62, lines(s.text, BOX - 20, 6.6))}${text("f-cmd", x(i) + 12, band + 148, [commands[i].replace("fixctl ", "").replace(" 468", "")])}`).join("");
  const next = how.steps.slice(1).map((_, i) => arrow(`M${x(i) + BOX} ${band + 34}H${x(i + 1) - 2}`)).join("");
  const loop = `M${mid(3)} ${band + 160}V${LANES.agent + 36}H${x(2) + BOX + 2}`;
  return `<svg viewBox="0 0 ${W} ${H}" aria-hidden="true" focusable="false">
<defs><marker id="tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="8" markerHeight="8" orient="auto-start-reverse"><path d="M1 1 7 4 1 7"/></marker></defs>
<rect class="f-band" x="${LABEL - 12}" y="${band}" width="${COL * 5 + 8}" height="172"/>
${label("you", 41)}${label("reviewer", LANES.reviewer + 41)}${label("fixctl", band + 38)}${label("agent", LANES.agent + 41)}
${node("you", 0, how.from.issue)}${node("agent", 1, how.from.probe)}${node("agent", 2, how.from.patch)}${node("reviewer", 3, how.from.verdict)}${node("you", 4, how.from.allow)}${node("you", 5, how.from.merge)}
${steps}${next}
${arrow(`M${mid(0)} 64V${band + 10}`)}${arrow(`M${mid(1)} ${LANES.agent + 8}V${band + 162}`)}${arrow(`M${mid(2)} ${LANES.agent + 8}V${band + 162}`)}${arrow(`M${mid(3)} ${LANES.reviewer + 64}V${band + 10}`)}${arrow(`M${mid(4)} 64V${band + 10}`)}
${arrow(`M${x(4) + BOX} ${band + 34}H${mid(5)}V66`)}
${arrow(loop, "f-loop")}${text("f-text", mid(3) + 14, LANES.agent + 32, lines(how.loop, 300, 6.6))}
</svg>`;
}
