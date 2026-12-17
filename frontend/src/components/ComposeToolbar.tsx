import { type Editor, useEditorState } from "@tiptap/react";

const controls = [
  { label: "Bold", mark: "bold", toggle: (editor: Editor) => editor.chain().focus().toggleBold().run() },
  { label: "Italic", mark: "italic", toggle: (editor: Editor) => editor.chain().focus().toggleItalic().run() },
  { label: "Bulleted list", mark: "bulletList", toggle: (editor: Editor) => editor.chain().focus().toggleBulletList().run() },
  { label: "Numbered list", mark: "orderedList", toggle: (editor: Editor) => editor.chain().focus().toggleOrderedList().run() },
];

export default function ComposeToolbar({ editor }: { editor: Editor }) {
  const active = useEditorState({
    editor,
    selector: ({ editor }) => controls.map(({ mark }) => editor.isActive(mark)),
  });

  return (
    <div role="group" aria-label="Message formatting" className="flex flex-wrap gap-1">
      {controls.map(({ label, toggle }, index) => (
        <button
          key={label}
          type="button"
          className="glass-button min-h-9 aria-pressed:bg-[var(--ui-selected)]"
          aria-pressed={active[index]}
          onMouseDown={(event) => event.preventDefault()}
          onClick={() => toggle(editor)}
        >
          {label}
        </button>
      ))}
    </div>
  );
}
