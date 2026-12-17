import assert from "node:assert/strict";
import { test } from "node:test";

import { mergeRecipients, parseRecipients } from "../src/components/composeRecipients.ts";

test("recipient entry accepts a mix of paste delimiters and standard address punctuation", () => {
  assert.deepEqual(parseRecipients(" one+tag@example.test;\n two.o'brien@Example.TEST, local@intranet "), {
    valid: ["one+tag@example.test", "two.o'brien@Example.TEST", "local@intranet"],
    invalid: [],
  });
});

test("recipient entry reports malformed addresses without dropping valid ones", () => {
  const invalid = [
    "invalid", "a..b@example.test", "x@example..test", "x@-example.test",
    "two words@example.test", `${"x".repeat(65)}@example.test`,
    `x@${"e".repeat(64)}.test`,
  ];
  assert.deepEqual(parseRecipients(["good@example.test", ...invalid].join(",")), {
    valid: ["good@example.test"],
    invalid,
  });
});

test("repeated chips preserve the first spelling and respect local-part case", () => {
  assert.deepEqual(
    mergeRecipients(["One@Example.test"], ["One@example.TEST", "one@example.test", "one@EXAMPLE.test"]),
    ["One@Example.test", "one@example.test"],
  );
});
