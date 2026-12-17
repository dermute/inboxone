const addressPattern = /^[a-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[a-z0-9!#$%&'*+/=?^_`{|}~-]+)*@[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)*$/i;

export function parseRecipients(input: string) {
  const valid: string[] = [];
  const invalid: string[] = [];
  for (const address of input.split(/[,;\n]+/).map((part) => part.trim()).filter(Boolean)) {
    const [local, domain] = address.split("@");
    if (address.length > 254 || local.length > 64 || !addressPattern.test(address)
        || domain.split(".").some((label) => label.length > 63)) {
      invalid.push(address);
    } else {
      valid.push(address);
    }
  }
  return { valid, invalid };
}

export function mergeRecipients(addresses: string[], added: string[]) {
  // Domains are case-insensitive. Preserve the local part as entered.
  const key = (address: string) => {
    const at = address.lastIndexOf("@");
    return address.slice(0, at + 1) + address.slice(at + 1).toLowerCase();
  };
  const seen = new Set(addresses.map(key));
  return [...addresses, ...added.filter((address) => {
    const normalized = key(address);
    if (seen.has(normalized)) return false;
    seen.add(normalized);
    return true;
  })];
}
