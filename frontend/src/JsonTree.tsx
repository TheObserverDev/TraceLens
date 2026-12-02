import React, { useState } from "react";

interface Props {
  data: unknown;
  name?: string;
  depth?: number;
}

const MAX_CHILDREN = 200;
const MAX_STRING_LEN = 4000;

export const JsonTree: React.FC<Props> = ({ data, name, depth = 0 }) => {
  const [open, setOpen] = useState(depth < 2);
  const [showAllChildren, setShowAllChildren] = useState(false);
  const [showFullString, setShowFullString] = useState(false);

  if (data === null || data === undefined) {
    return (
      <div className="jt-leaf">
        {name !== undefined && <span className="jt-key">{name}: </span>}
        <span className="jt-null">{data === null ? "null" : "undefined"}</span>
      </div>
    );
  }

  if (typeof data === "boolean") {
    return (
      <div className="jt-leaf">
        {name !== undefined && <span className="jt-key">{name}: </span>}
        <span className="jt-bool">{String(data)}</span>
      </div>
    );
  }

  if (typeof data === "number") {
    return (
      <div className="jt-leaf">
        {name !== undefined && <span className="jt-key">{name}: </span>}
        <span className="jt-num">{data}</span>
      </div>
    );
  }

  if (typeof data === "string") {
    const tooLong = data.length > MAX_STRING_LEN && !showFullString;
    return (
      <div className="jt-leaf">
        {name !== undefined && <span className="jt-key">{name}: </span>}
        <span className="jt-str">"{tooLong ? `${data.slice(0, MAX_STRING_LEN)}…` : data}"</span>
        {tooLong && (
          <button
            type="button"
            className="row-copy-btn"
            style={{ marginLeft: 6 }}
            onClick={() => setShowFullString(true)}
          >
            Show full ({data.length.toLocaleString()} chars)
          </button>
        )}
      </div>
    );
  }

  const isArray = Array.isArray(data);
  const entries = isArray
    ? (data as unknown[]).map((v, i) => [String(i), v] as const)
    : Object.entries(data as Record<string, unknown>);
  const visibleEntries = showAllChildren ? entries : entries.slice(0, MAX_CHILDREN);

  return (
    <div className="jt-node">
      <button type="button" className="jt-toggle" onClick={() => setOpen(!open)}>
        <span className="jt-arrow">{open ? "▾" : "▸"}</span>
        {name !== undefined && <span className="jt-key">{name}: </span>}
        <span className="jt-meta">
          {isArray ? `Array(${entries.length})` : `Object{${entries.length}}`}
        </span>
      </button>
      {open && (
        <div className="jt-children">
          {visibleEntries.map(([k, v]) => (
            <JsonTree key={k} name={k} data={v} depth={depth + 1} />
          ))}
          {!showAllChildren && entries.length > MAX_CHILDREN && (
            <button
              type="button"
              className="row-copy-btn"
              style={{ marginTop: 4 }}
              onClick={() => setShowAllChildren(true)}
            >
              Show remaining {(entries.length - MAX_CHILDREN).toLocaleString()} items
            </button>
          )}
        </div>
      )}
    </div>
  );
};
