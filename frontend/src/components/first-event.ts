/**
 * The commands that send a first event. Each reads the key from the shell, so
 * the requests themselves are safe to share.
 */

/** The languages the request is written in. */
export type SnippetLanguage = 'curl' | 'python' | 'typescript';

/** One way to send a first event. */
export interface Snippet {
  /** The language. */
  value: SnippetLanguage;
  /** Its name. */
  label: string;
  /** The code to run. */
  code: string;
}

/**
 * Asks for the key without showing it and puts it in the shell, in bash and zsh.
 * It never holds the key, because shells save the commands they run.
 */
export const KEY_COMMAND =
  "printf 'API key: '; read -rs WAXTRAIL_API_KEY; export WAXTRAIL_API_KEY; echo";

/**
 * Writes the request that sends a first event, in each language. Python and
 * TypeScript need no package.
 *
 * @param origin - The API's origin.
 * @returns The snippets, in the order they are offered.
 */
export function firstEventSnippets(origin: string): readonly Snippet[] {
  const url = `${origin}/v1/events`;
  return [
    {
      value: 'curl',
      label: 'curl',
      code: `curl ${url} \\
  -H "Authorization: Bearer $WAXTRAIL_API_KEY" \\
  -H 'Content-Type: application/json' \\
  -d @- <<EOF
{
  "events": [
    {
      "organization_id": "my-organization",
      "action": "invoice.approved",
      "occurred_at": "$(date -u +%Y-%m-%dT%H:%M:%SZ)",
      "actor": { "id": "user-1", "name": "Ada" }
    }
  ]
}
EOF`,
    },
    {
      value: 'python',
      label: 'Python',
      code: `import json
import os
from datetime import UTC, datetime
from urllib.request import Request, urlopen

event = {
    "organization_id": "my-organization",
    "action": "invoice.approved",
    "occurred_at": datetime.now(UTC).isoformat(),
    "actor": {"id": "user-1", "name": "Ada"},
}
request = Request(
    "${url}",
    data=json.dumps({"events": [event]}).encode(),
    headers={
        "Authorization": f"Bearer {os.environ['WAXTRAIL_API_KEY']}",
        "Content-Type": "application/json",
    },
)
with urlopen(request) as response:
    print(response.read().decode())`,
    },
    {
      value: 'typescript',
      label: 'TypeScript',
      code: `const event = {
  organization_id: 'my-organization',
  action: 'invoice.approved',
  occurred_at: new Date().toISOString(),
  actor: { id: 'user-1', name: 'Ada' },
};
const response = await fetch('${url}', {
  method: 'POST',
  headers: {
    Authorization: \`Bearer \${process.env.WAXTRAIL_API_KEY}\`,
    'Content-Type': 'application/json',
  },
  body: JSON.stringify({ events: [event] }),
});
console.log(await response.json());`,
    },
  ];
}
