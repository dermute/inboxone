const assert = require("node:assert/strict");

module.exports = async function verifyComposer({ browser, base, setItems, makeMessage }) {
  const context = await browser.newContext({
    viewport: { width: 320, height: 568 }, isMobile: true, hasTouch: true,
  });
  const page = await context.newPage();
  const subject = "Composer synthetic draft";
  const draftBody = "Synthetic formatted content 3189";
  const requests = [];
  let releaseFirst;
  const firstResponse = new Promise((resolve) => { releaseFirst = resolve; });

  await page.route("**/api/messages/6100/reply", async (route) => {
    requests.push(route.request().postDataJSON());
    if (requests.length === 1) {
      await firstResponse;
      await route.fulfill({ status: 502, json: { detail: "Synthetic SMTP unavailable" } });
    } else if (requests.length === 2) {
      await route.fulfill({ json: { sent: false, warning: null, rejected_recipients: ["hidden@example.test"] } });
    } else {
      await route.fulfill({ json: { sent: true, warning: null, rejected_recipients: ["hidden@example.test"] } });
    }
  });

  try {
    setItems([{ ...makeMessage(6100, subject), from_addr: "original@example.test" }]);
    await page.goto(base + "/inbox");
    const password = page.getByLabel("App password");
    if (await password.isVisible()) {
      await password.fill("synthetic");
      await page.getByRole("button", { name: "Sign in" }).click();
    }
    const message = page.getByRole("button", { name: new RegExp(subject) });
    await message.waitFor();
    await page.getByRole("button", { name: "Open accounts and folders" }).tap();
    await page.getByRole("link", { name: "Settings", exact: true }).tap();
    await page.getByRole("link", { name: /Back to inbox/ }).tap();
    await message.tap();
    await page.getByRole("button", { name: "Reply", exact: true }).tap();
    const composer = page.getByRole("dialog", { name: "Reply", exact: true });
    const button = (name) => composer.getByRole("button", { name, exact: true });
    await button("Remove original@example.test").tap();
    assert.ok(await composer.getByLabel("From", { exact: true }).inputValue());
    const to = composer.getByLabel("To", { exact: true });
    await to.fill("bad");
    await to.press("Enter");
    await composer.getByText("Enter a valid email address.").waitFor();
    await button("Send").tap();
    await composer.getByText("Correct the invalid email addresses before sending.").waitFor();
    assert.equal(requests.length, 0);
    await to.fill("first@example.test");
    await to.press(",");
    await button("Remove first@example.test").waitFor();
    await composer.getByLabel("Cc", { exact: true }).fill("copy@example.test");
    await composer.getByLabel("Bcc", { exact: true }).fill("hidden@example.test");
    await composer.getByLabel("Subject").fill(subject);
    const editor = composer.getByRole("textbox", { name: "Message body" });
    await editor.tap();
    await editor.press("ControlOrMeta+a");
    await editor.press("Backspace");
    await button("Bold").tap();
    await editor.pressSequentially(draftBody);
    assert.equal(await editor.locator("strong").innerText(), draftBody);
    const bounds = await composer.boundingBox();
    assert.ok(bounds.x >= 0 && bounds.y >= 0 && bounds.x + bounds.width <= 320 && bounds.y + bounds.height <= 568);
    await button("Cancel").tap();
    const discard = page.getByRole("dialog", { name: "Discard draft?" });
    await discard.getByRole("button", { name: "Keep editing" }).tap();
    await discard.waitFor({ state: "hidden" });
    assert.equal(await editor.innerText(), draftBody);

    // SPA history navigation keeps the draft alive across page changes.
    await page.goBack();
    await page.waitForURL("**/settings/accounts");
    assert.equal(await editor.innerText(), draftBody);
    await page.goForward();
    await page.waitForURL("**/inbox");

    // Check native reload behavior and reject the dialog to keep the draft.
    const dialogEvent = page.waitForEvent("dialog");
    const reloading = page.reload().catch(() => {});
    const warning = await dialogEvent;
    assert.equal(warning.type(), "beforeunload");
    await warning.dismiss();
    await reloading;
    assert.equal(await editor.innerText(), draftBody);
    const persisted = await page.evaluate(async () => ({
      local: { ...localStorage },
      session: { ...sessionStorage },
      databases: await indexedDB.databases(),
      caches: await caches.keys(),
    }));
    assert.ok(!JSON.stringify(persisted).includes(draftBody));
    assert.deepEqual(persisted.databases, []);
    assert.deepEqual(persisted.caches, []);

    const sent = page.waitForRequest("**/api/messages/6100/reply");
    await button("Send").tap();
    await sent;
    await composer.getByRole("status").filter({ hasText: "Sending…" }).waitFor();
    assert.equal(await button("Cancel").isDisabled(), true);
    assert.equal(await composer.getByLabel("Subject").isDisabled(), true);
    assert.equal(await editor.getAttribute("contenteditable"), "false");
    assert.equal(await editor.innerText(), draftBody);
    await page.keyboard.press("Escape");
    assert.equal(await composer.isVisible(), true);
    releaseFirst();

    await composer.getByText("Synthetic SMTP unavailable").waitFor();
    assert.equal(await editor.getAttribute("contenteditable"), "true");
    assert.equal(await editor.innerText(), draftBody);
    await button("Send").tap();
    await composer.getByText(/rejected every recipient/).waitFor();
    assert.equal(await editor.innerText(), draftBody);
    await button("Send").tap();
    const accepted = page.getByRole("dialog", { name: "Message accepted by server" });
    await accepted.getByText("hidden@example.test", { exact: true }).waitFor();
    assert.equal(await accepted.getByRole("button", { name: "Send", exact: true }).count(), 0);
    assert.equal(requests.length, 3);
    for (const request of requests) {
      assert.deepEqual(request.to, ["first@example.test"]);
      assert.deepEqual(request.cc, ["copy@example.test"]);
      assert.deepEqual(request.bcc, ["hidden@example.test"]);
      assert.equal(request.subject, subject);
      assert.match(request.body_html, new RegExp(`<strong>${draftBody}</strong>`));
    }
    await accepted.getByRole("button", { name: "Close", exact: true }).tap();
    await accepted.waitFor({ state: "hidden" });

    if (await message.isVisible()) await message.tap();
    await page.getByRole("button", { name: "Reply", exact: true }).tap();
    await composer.getByLabel("Subject").fill("Unsaved subject");
    await page.keyboard.press("Escape");
    await discard.getByRole("button", { name: "Discard", exact: true }).tap();
    await composer.waitFor({ state: "hidden" });
    await page.getByRole("button", { name: "Reply", exact: true }).tap();
    assert.notEqual(await composer.getByLabel("Subject").inputValue(), "Unsaved subject");
  } finally {
    releaseFirst();
    await context.close();
  }
  console.log("Browser checks passed for mobile composer, recipient validation, Bcc, formatting, draft protection and submission outcomes.");
};
