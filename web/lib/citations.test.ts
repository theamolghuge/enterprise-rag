import assert from "node:assert/strict";
import { test } from "node:test";
import { citationSegments } from "./citations.ts";

test("text with no citation stays a single span", () => {
  assert.deepEqual(citationSegments("He worked at Infosys."), [
    { text: "He worked at Infosys." },
  ]);
});

test("a citation is lifted out of the surrounding text", () => {
  assert.deepEqual(citationSegments("Infosys [1] and Accenture [2]."), [
    { text: "Infosys " },
    { citation: 1 },
    { text: " and Accenture " },
    { citation: 2 },
    { text: "." },
  ]);
});

test("adjacent citations do not swallow each other", () => {
  assert.deepEqual(citationSegments("Pune [1][2]"), [
    { text: "Pune " },
    { citation: 1 },
    { citation: 2 },
  ]);
});

test("a citation at the very start needs no leading span", () => {
  assert.deepEqual(citationSegments("[3] closes on 14 March"), [
    { citation: 3 },
    { text: " closes on 14 March" },
  ]);
});

test("double digits are one citation, not two", () => {
  assert.deepEqual(citationSegments("see [12]"), [
    { text: "see " },
    { citation: 12 },
  ]);
});

test("a half-arrived marker stays literal until its bracket closes", () => {
  // Tokens land one at a time, so this runs against every prefix of the answer.
  assert.deepEqual(citationSegments("Infosys [1"), [{ text: "Infosys [1" }]);
});

test("brackets that are not citations are left alone", () => {
  // Citation indices start at 1 upstream, so [0] is ordinary text — often an array subscript.
  for (const text of ["an [aside]", "array[0]", "[]", "[1.5]", "[01]", "[123]"]) {
    assert.deepEqual(citationSegments(text), [{ text }], text);
  }
});

test("every prefix of a streamed answer round-trips to the original text", () => {
  const answer = "Infosys [1], Accenture [2] and Globant [10] in Pune.";
  for (let i = 0; i <= answer.length; i++) {
    const prefix = answer.slice(0, i);
    const rebuilt = citationSegments(prefix)
      .map((segment) => ("text" in segment ? segment.text : `[${segment.citation}]`))
      .join("");
    assert.equal(rebuilt, prefix, `prefix of length ${i}`);
  }
});
