// Automated accessibility checks for rendered components. jsdom does no layout, so colour
// contrast cannot be measured here; everything else axe checks for WCAG 2.2 A and AA runs.

import axe from "axe-core";

export async function axeViolations(container: Element): Promise<string[]> {
  const result = await axe.run(container, {
    runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"] },
    rules: { "color-contrast": { enabled: false } },
  });
  return result.violations.map((v) => `${v.id}: ${v.help} (${v.nodes.map((n) => n.target.join(" ")).join(", ")})`);
}
