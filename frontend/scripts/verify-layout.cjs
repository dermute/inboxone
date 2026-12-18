const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

const viewports = [
  [1920, 1080], [1366, 768], [1024, 768], [768, 1024], [390, 844], [320, 568],
];

module.exports = async function verifyLayout({ browser, base, setItems, makeMessage }) {
  const subject = "Quarterly access review · Approval requested";
  const senders = ["Nora Ellis", "Alex Nwosu", "Priya Singh", "Samuel Ortega", "Maya Chen", "Rosa Méndez"];
  const subjects = [subject, "Re: Revised vendor agreement", "Invoice #02841 is ready",
    "Research notes from Tuesday", "Updated schedule for site visits", "March statement available"];
  const snippets = [
    "I’ve attached the updated access review. Could you confirm the owners in column D by Friday?",
    "Thanks for your edits. The revised agreement now includes the changes to the renewal terms.",
    "The invoice for your February workspace subscription is available in your account.",
    "Here are the session notes and the three follow-up questions we discussed.",
    "The Thursday visit has moved to 10 a.m. The rest of the schedule is unchanged.",
    "Your monthly summary is ready to view. Please contact us if you notice any discrepancies.",
  ];
  setItems(Array.from({ length: 28 }, (_, index) => {
    const item = index % subjects.length;
    const second = index % 2 !== 0;
    return {
      ...makeMessage(5000 + index, subjects[item], second ? 3 : 1, second ? 2 : 1),
      from_name: senders[item],
      from_addr: `${senders[item].split(" ")[0].toLowerCase()}@example.test`,
      to_addrs: ["operations@example.test"],
      cc_addrs: ["access-review@example.test"],
      snippet: snippets[item],
      text_body: `Hi,\n\n${snippets[item]}\n\nThe attached worksheet includes the latest changes. Please check the outstanding entries before the next team meeting.\n\nThanks,\n${senders[item]}`,
      date_sent: new Date(Date.UTC(2026, 2, 20, 12 - index)).toISOString(),
      is_seen: index % 3 !== 0,
    };
  }).map((message, index) => index === 0 ? {
    ...message,
    has_attachments: true,
    attachments: [{ part_index: "1", filename: "Quarterly access review.xlsx", size: 29840 }],
  } : message));
  const output = process.env.INBOX_SCREENSHOTS;
  if (output) fs.mkdirSync(output, { recursive: true });

  for (const [width, height] of viewports) {
    for (const colorScheme of ["light", "dark"]) {
      const touch = width < 1024;
      const context = await browser.newContext({
        viewport: { width, height }, colorScheme, hasTouch: touch, reducedMotion: "reduce",
      });
      const page = await context.newPage();
      const screenshot = async (name) => {
        if (output) await page.screenshot({ path: path.join(output, `${width}x${height}-${colorScheme}-${name}.png`) });
      };
      try {
        await page.goto(base + "/inbox");
        const row = page.locator("[data-msg-row='5000']");
        await row.waitFor();
        assert.equal(await page.locator("html").evaluate((root) => root.classList.contains("dark")), colorScheme === "dark");
        assert(await page.evaluate(() => matchMedia("(prefers-reduced-motion: reduce)").matches));
        const contrastRatios = await page.evaluate(() => {
          const root = getComputedStyle(document.documentElement);
          const luminance = (name) => {
            const hex = root.getPropertyValue(`--ui-${name}`).trim().slice(1);
            const rgb = (hex.length === 3 ? hex.split("").map((digit) => digit.repeat(2)) : hex.match(/../g))
              .map((channel) => parseInt(channel, 16) / 255)
              .map((channel) => channel <= .04045 ? channel / 12.92 : ((channel + .055) / 1.055) ** 2.4);
            return .2126 * rgb[0] + .7152 * rgb[1] + .0722 * rgb[2];
          };
          return [["text", "surface"], ["muted", "surface"], ["accent", "selected"]].map((pair) => {
            const [a, b] = pair.map(luminance);
            return (Math.max(a, b) + .05) / (Math.min(a, b) + .05);
          });
        });
        assert(contrastRatios.every((ratio) => ratio >= 4.5));
        const rail = page.getByRole("navigation", { name: "Accounts and folders" });
        const drawer = page.getByRole("button", { name: "Open accounts and folders" });
        assert.equal(await rail.isVisible(), !touch);
        await screenshot("inbox");

        if (touch) {
          await drawer.tap();
          await rail.waitFor();
          await rail.getByRole("button", { name: /Expand folders for/ }).first().tap();
          await screenshot("drawer");
          if (width === 768) {
            await page.keyboard.press("Escape");
          } else {
            await page.getByRole("button", { name: "Close", exact: true }).tap();
          }
          await rail.waitFor({ state: "hidden" });
          // Radix restores focus after the drawer leaves the DOM.
          await drawer.and(page.locator(":focus")).waitFor({ timeout: 5000 });
          await row.tap();
        } else {
          await row.click();
        }
        await page.getByRole("heading", { name: subject, exact: true }).waitFor();
        const body = page.frameLocator('iframe[title="message-body"]');
        await body.getByText(snippets[0], { exact: false }).waitFor();
        assert.equal(await body.locator("html").evaluate((root) => getComputedStyle(root).colorScheme), colorScheme);
        assert.equal(await row.isVisible(), !touch);
        assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth));
        await screenshot("reading");
        if (touch) {
          await page.getByRole("button", { name: "Back to message list" }).tap();
          await page.waitForFunction(() => document.activeElement?.getAttribute("data-msg-row") === "5000");
        }

        if (width === 1366 && colorScheme === "light") {
          const sidebarHandle = page.getByRole("separator", { name: "Resize accounts and folders" });
          const listHandle = page.getByRole("separator", { name: "Resize message list" });
          const widthOf = async (handle) => Number(await handle.getAttribute("aria-valuenow"));
          const originalSidebar = await widthOf(sidebarHandle);
          await sidebarHandle.focus();
          await page.keyboard.press("ArrowRight");
          assert.equal(await widthOf(sidebarHandle), originalSidebar + 16);
          assert.equal(await sidebarHandle.evaluate((handle) => getComputedStyle(handle).outlineStyle), "solid");
          const originalList = await widthOf(listHandle);
          // The keyboard resize moves this divider. Wait for a stable, hittable target.
          await listHandle.hover();
          const target = await listHandle.boundingBox();
          await page.mouse.down();
          await page.mouse.move(target.x + target.width / 2 + 25, target.y + target.height / 2, { steps: 4 });
          await page.mouse.up();
          await listHandle.and(page.locator(`[aria-valuenow="${originalList + 25}"]`)).waitFor({ timeout: 5000 });
          await page.getByRole("link", { name: "Settings" }).click();
          const density = page.getByLabel("Message density");
          await density.selectOption("compact");
          await screenshot("settings");
          await page.getByRole("link", { name: "Back to inbox" }).click();
          await row.waitFor();
          await screenshot("compact");
          await page.reload();
          await row.waitFor();
          assert.equal(await widthOf(sidebarHandle), originalSidebar + 16);
          assert.equal(await widthOf(listHandle), originalList + 25);
          assert.equal(await page.locator("body").getAttribute("data-density"), "compact");
          assert.equal(await row.locator("..").evaluate((element) => getComputedStyle(element).paddingTop), "4px");
          await page.getByRole("button", { name: "Dark", exact: true }).click();
          await page.locator("html.dark").waitFor();
          await page.emulateMedia({ colorScheme: "dark" });
          await page.getByRole("button", { name: "Light", exact: true }).click();
          await page.locator("html:not(.dark)").waitFor();
          await page.getByRole("button", { name: "Match system" }).click();
          await page.locator("html.dark").waitFor();
          await page.emulateMedia({ colorScheme: "light" });
          await page.locator("html:not(.dark)").waitFor();
        }
      } finally {
        await context.close();
      }
    }
  }
  console.log("Browser checks passed for pane resizing and persistence, density, light/dark/system themes, reduced motion, keyboard focus and six desktop/tablet/phone viewports.");
};
