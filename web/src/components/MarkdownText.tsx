import React from "react";

/**
 * Lightweight, safe React Markdown renderer (no dangerouslySetInnerHTML, zero XSS risk).
 * Supports headings, bold, italic, inline code, bullet/numbered lists, paragraphs, and line breaks.
 */
function renderInline(text: string, keyPrefix: string): React.ReactNode[] {
  const parts: React.ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*)/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      parts.push(<strong key={`${keyPrefix}-b-${idx}`}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("`") && token.endsWith("`")) {
      parts.push(
        <code key={`${keyPrefix}-c-${idx}`} className="md-code">
          {token.slice(1, -1)}
        </code>
      );
    } else if (token.startsWith("*") && token.endsWith("*")) {
      parts.push(<em key={`${keyPrefix}-i-${idx}`}>{token.slice(1, -1)}</em>);
    }
    lastIndex = match.index + token.length;
    idx += 1;
  }

  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

export function MarkdownText({ content }: { content: string }) {
  const lines = content.replace(/\r\n/g, "\n").split("\n");
  const blocks: React.ReactNode[] = [];
  let i = 0;

  while (i < lines.length) {
    const raw = lines[i];
    const line = raw.trim();

    if (!line) {
      i += 1;
      continue;
    }

    // Headings
    const headingMatch = line.match(/^(#{1,3})\s+(.+)$/);
    if (headingMatch) {
      const level = headingMatch[1].length;
      const text = headingMatch[2];
      if (level === 1) {
        blocks.push(
          <h3 key={`h-${i}`} className="md-h">
            {renderInline(text, `h-${i}`)}
          </h3>
        );
      } else {
        blocks.push(
          <h4 key={`h-${i}`} className="md-h">
            {renderInline(text, `h-${i}`)}
          </h4>
        );
      }
      i += 1;
      continue;
    }

    // Unordered list
    if (/^[-*•]\s+/.test(line)) {
      const items: React.ReactNode[] = [];
      let j = i;
      while (j < lines.length && /^[-*•]\s+/.test(lines[j].trim())) {
        const itemText = lines[j].trim().replace(/^[-*•]\s+/, "");
        items.push(<li key={`ul-${j}`}>{renderInline(itemText, `ul-${j}`)}</li>);
        j += 1;
      }
      blocks.push(
        <ul key={`ulist-${i}`} className="md-list">
          {items}
        </ul>
      );
      i = j;
      continue;
    }

    // Ordered list
    if (/^\d+\.\s+/.test(line)) {
      const items: React.ReactNode[] = [];
      let j = i;
      while (j < lines.length && /^\d+\.\s+/.test(lines[j].trim())) {
        const itemText = lines[j].trim().replace(/^\d+\.\s+/, "");
        items.push(<li key={`ol-${j}`}>{renderInline(itemText, `ol-${j}`)}</li>);
        j += 1;
      }
      blocks.push(
        <ol key={`olist-${i}`} className="md-list md-olist">
          {items}
        </ol>
      );
      i = j;
      continue;
    }

    // Paragraph (collect consecutive plain lines)
    const pLines: string[] = [line];
    let j = i + 1;
    while (
      j < lines.length &&
      lines[j].trim() !== "" &&
      !/^(#{1,3})\s+/.test(lines[j].trim()) &&
      !/^[-*•]\s+/.test(lines[j].trim()) &&
      !/^\d+\.\s+/.test(lines[j].trim())
    ) {
      pLines.push(lines[j].trim());
      j += 1;
    }
    blocks.push(
      <p key={`p-${i}`} className="md-p">
        {pLines.map((pl, idx) => (
          <React.Fragment key={`pl-${i}-${idx}`}>
            {idx > 0 && <br />}
            {renderInline(pl, `p-${i}-${idx}`)}
          </React.Fragment>
        ))}
      </p>
    );
    i = j;
  }

  return <div className="md-root">{blocks}</div>;
}
