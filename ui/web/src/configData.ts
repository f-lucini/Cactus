/**
 * The config file's own mapping, as the settings forms edit it: plain
 * helpers to read and write a key by its path. A value left empty removes
 * the key (and parents left empty), so the file only says what it sets.
 */

export type Data = Record<string, unknown>;

export function asList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(String);
  if (typeof value === 'string') return [value];
  return [];
}

export function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === 'object' && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

export function isEmpty(value: unknown): boolean {
  return value === undefined || value === null || value === '' || (Array.isArray(value) && value.length === 0) ||
    (typeof value === 'object' && !Array.isArray(value) && Object.keys(value as object).length === 0);
}

/** `data` with `path` set to `value`; an empty value removes the key, and parents left empty go too. */
export function setPath(data: Data, path: string[], value: unknown): Data {
  const [key, ...rest] = path;
  const next = { ...data };
  const child = rest.length ? setPath(asRecord(data[key]), rest, value) : value;
  if (isEmpty(child)) delete next[key];
  else next[key] = child;
  return next;
}

export function getPath(data: Data, path: string[]): unknown {
  return path.reduce<unknown>((node, key) => asRecord(node)[key], data);
}

export function parseList(text: string): string[] {
  return text.split(/[\n,]/).map((x) => x.trim()).filter(Boolean);
}

/** The agents the file names, in its order: a name, a comma-separated string or a list. */
export function fileAgentList(value: unknown): string[] {
  if (Array.isArray(value)) return asList(value);
  return typeof value === 'string' && value ? value.split(',').map((a) => a.trim()).filter(Boolean) : [];
}

/**
 * The file's `agent` key for a set of agents: one is written as a name, several as a list, none as
 * `none`; the editor's default (`defaults`) is left unset.
 */
export function agentValue(next: string[], defaults: string[]): unknown {
  if (next.join(',') === defaults.join(',')) return undefined;
  return next.length === 0 ? 'none' : next.length === 1 ? next[0] : next;
}

/** `egress: allowlist` is short for {mode: allowlist}: the mapping with `key` set, keeping the mode. */
export function egressWith(data: Data, key: string, value: unknown): Record<string, unknown> {
  return { ...(typeof data.egress === 'string' ? { mode: data.egress } : asRecord(data.egress)), [key]: value };
}

function isMapping(value: unknown): value is Record<string, unknown> {
  return !!value && typeof value === 'object' && !Array.isArray(value);
}

/**
 * The `KEY=VALUE` items (`cactus start -s`) that turn `before` into `after`:
 * one per value that differs, in YAML (JSON is YAML); a key gone is `KEY=`,
 * its default. The server checks each as the same value in the file.
 */
export function settingsBetween(before: unknown, after: unknown, prefix = ''): string[] {
  // A section on one side only is compared with an empty one: a whole section set at once would
  // replace the file's (its lists of hosts with it).
  if ((isMapping(before) || before === undefined) && (isMapping(after) || after === undefined) && (before || after)) {
    const b = before ?? {}, a = after ?? {};
    return [...new Set([...Object.keys(b), ...Object.keys(a)])]
      .flatMap((k) => settingsBetween(b[k], a[k], prefix ? `${prefix}.${k}` : k));
  }
  if (JSON.stringify(before) === JSON.stringify(after)) return [];
  return [`${prefix}=${after === undefined || after === null ? '' : JSON.stringify(after)}`];
}

/** With mcp_only, the AWS MCP Server's tools are allowed whatever `allowed_tools` says (Config.session_allowed_tools). */
export const AWS_MCP_TOOLS = 'mcp__aws-mcp__*';
