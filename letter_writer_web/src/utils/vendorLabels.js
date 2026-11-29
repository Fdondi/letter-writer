// claude_code and cursor are harnesses, not vendors: the vendor is the model's maker, the harness
// (how the desktop reaches it, on a subscription) is in brackets. Other vendors show their key.
const HARNESS_LABELS = { claude_code: "Anthropic [Code]", cursor: "Grok [Cursor]" };

export function vendorLabel(vendor) {
  return HARNESS_LABELS[vendor] || vendor;
}
