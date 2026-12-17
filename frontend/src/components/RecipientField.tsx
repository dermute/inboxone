import { useState } from "react";

import { mergeRecipients, parseRecipients } from "./composeRecipients";

export interface Recipients {
  addresses: string[];
  input: string;
}

export default function RecipientField({ label, value, onChange }: {
  label: "To" | "Cc" | "Bcc";
  value: Recipients;
  onChange: (value: Recipients) => void;
}) {
  const [invalid, setInvalid] = useState(false);
  const id = `compose-${label.toLowerCase()}`;

  function commit(text = value.input) {
    if (!text.trim()) return;
    const { valid, invalid } = parseRecipients(text);
    setInvalid(invalid.length > 0);
    onChange({ addresses: mergeRecipients(value.addresses, valid), input: invalid.join(", ") });
  }

  return (
    <div className="grid gap-1">
      <label htmlFor={id} className="text-sm font-medium">{label}</label>
      <div className="input flex min-w-0 flex-wrap items-center gap-1.5 focus-within:ring-2">
        {value.addresses.map((address, index) => (
          <button
            key={`${address}-${index}`}
            type="button"
            aria-label={`Remove ${address}`}
            onClick={() => onChange({
              ...value, addresses: value.addresses.filter((_, position) => position !== index),
            })}
            className="flex min-h-8 max-w-full items-center gap-1 rounded-md bg-[var(--ui-selected)] px-2 text-sm"
          >
            <span className="min-w-0 break-all text-left">{address}</span>
            <span aria-hidden="true">×</span>
          </button>
        ))}
        <input
          id={id}
          autoComplete="off"
          autoCapitalize="none"
          spellCheck={false}
          inputMode="email"
          value={value.input}
          aria-invalid={invalid || undefined}
          aria-describedby={invalid ? `${id}-error` : undefined}
          onChange={(event) => {
            setInvalid(false);
            onChange({ ...value, input: event.target.value });
          }}
          onBlur={() => commit()}
          onPaste={(event) => {
            const text = event.clipboardData.getData("text");
            if (!/[,;\n]/.test(text)) return;
            event.preventDefault();
            const start = event.currentTarget.selectionStart ?? value.input.length;
            const end = event.currentTarget.selectionEnd ?? start;
            commit(value.input.slice(0, start) + text + value.input.slice(end));
          }}
          onKeyDown={(event) => {
            if (event.nativeEvent.isComposing || !["Enter", ",", ";"].includes(event.key)) return;
            event.preventDefault();
            commit();
          }}
          className="min-h-8 min-w-24 flex-1 bg-transparent outline-none"
        />
      </div>
      {invalid && <p id={`${id}-error`} className="text-sm text-red-600 dark:text-red-400">Enter a valid email address.</p>}
    </div>
  );
}
