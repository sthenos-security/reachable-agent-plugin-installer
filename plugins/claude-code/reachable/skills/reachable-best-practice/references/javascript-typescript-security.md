# javascript-typescript-security

Load when writing JavaScript, TypeScript, or Node.

## Process execution

```js
// risky — exec runs a shell
exec(`git clone ${repoUrl}`);

// preferred — no shell, arguments passed separately
if (repoUrl.startsWith("-") || !REPO_URL.test(repoUrl)) throw new Error("refused argument");
execFile("git", ["clone", repoUrl], { timeout: config.gitTimeoutMs });
```

A fixed program found the way the original code found it (a PATH lookup or a
path from configuration, never a hard-coded absolute path), every input-derived argument checked against a strict pattern,
any argument starting with `-` refused (`--upload-pack=...` is argument injection), and a timeout
from the project's configuration. `spawn` with `shell: true` reintroduces the problem. Never build a
command string from input.

## SQL and NoSQL

```js
// risky
db.query(`SELECT * FROM users WHERE email = '${email}'`);

// preferred
db.query("SELECT * FROM users WHERE email = $1", [email]);
```

ORMs bind by default; raw escape hatches (`sequelize.query`, `knex.raw`, `$queryRawUnsafe`) do not.
Prisma: `$queryRaw` with a tagged template binds, `$queryRawUnsafe` does not.

MongoDB: a request body parsed as an object can supply operators where you expected a scalar, so
`{ email: req.body.email }` can become `{ email: { $ne: null } }`. Turn each value into an exact
scalar string before it reaches the query and refuse anything else (null, an object, an array): a
small helper such as `exactString(value)`, or a zod `z.string()` schema.

## Filesystem

```js
// risky
fs.readFile(path.join(BASE, req.params.name));

// preferred — resolve the real path, then contain
const base = fs.realpathSync(BASE);
let target;
try {
  target = fs.realpathSync(path.join(base, req.params.name));
} catch {
  return res.status(404).end();
}
if (target !== base && !target.startsWith(base + path.sep)) {
  return res.status(403).end();
}
```

`path.join`, `path.resolve` and `path.normalize` work on the string only: a symlink inside `BASE`
still escapes. `fs.realpathSync` resolves links (for a file you are about to create, resolve its
parent directory), then the prefix check contains. The `base + path.sep` form matters — a bare
`startsWith(base)` also matches `/data-other`.

## HTML and DOM

```js
// risky
el.innerHTML = userComment;
// React
<div dangerouslySetInnerHTML={{ __html: userComment }} />

// preferred
el.textContent = userComment;
// server output: HTML-escape every input-derived value (an escapeHtml helper) before res.send
```

React, Vue, Angular, and Svelte escape interpolated values by default. The risk is the escape
hatches (`dangerouslySetInnerHTML`, `v-html`, `bypassSecurityTrust*`, `{@html}`) and URL attributes
— `href={userValue}` accepts `javascript:`, so validate the scheme.

## Dynamic execution

`eval`, `new Function`, `setTimeout("string")`, and `vm.runInNewContext` on input-derived strings are
sinks. `vm` is not a security sandbox. Use a dispatch object keyed by permitted operation names.

## Prototype pollution

Recursive merges and `JSON.parse` output written into objects can set `__proto__`, `constructor`, or
`prototype` and affect every object in the process.

```js
// preferred — never merge untrusted input; copy only the keys you expect, as scalars, into a fresh object
const ALLOWED = ["displayName", "timezone"];
const settings = {};
for (const key of ALLOWED) {
  if (typeof input[key] === "string") settings[key] = input[key];
}
```

A list of refused keys inside a merge misses paths; copy allowlisted keys instead. Same class of
problem: unbounded `key` from input used as an object index — use a `Map` for input-keyed
collections.

## Express and API handlers

- Put the auth middleware on the router, not on individual routes you have to remember.
- Object-level check inside each handler: `findOne({ _id: id, ownerId: req.user.id })`.
- Validate bodies with a schema (zod, joi, valibot) rather than reading fields ad hoc.
- Mass assignment: never pass `req.body` straight into a model create or update. Pick fields
  explicitly, or the client can set `role`, `isAdmin`, or `balance`.
- `express.json({ limit: "100kb" })` — an unbounded body limit is a trivial DoS.
- CORS: `origin: true` reflects any origin. With `credentials: true` that is effectively public.
  Name the origins.

## Outbound requests

Set an explicit timeout (`AbortSignal.timeout(10_000)` with `fetch`). Decide on redirects
deliberately (`redirect: "error"` when the destination is input-influenced). An input-influenced
destination is built from a fixed allowlisted host (`core-security.md` §6). Never set
`NODE_TLS_REJECT_UNAUTHORIZED = "0"`.

## Secrets and client bundles

Anything reaching the browser bundle is public. In Next.js, `NEXT_PUBLIC_*` is shipped to the
client; in Vite, `VITE_*`. Server-only secrets must not carry those prefixes and must not be
imported into client components. Keep tokens out of `localStorage` when an httpOnly cookie is
available.

## Cryptography and randomness

```js
// risky
const token = Math.random().toString(36).slice(2);

// preferred
const token = crypto.randomBytes(32).toString("base64url");
```

`crypto.timingSafeEqual` for comparing tokens and MACs (both buffers, same length). Password
storage: argon2 or bcrypt.

## Dependencies

Do not invent package names — hallucinated names are a supply-chain risk in themselves. Prefer a
dependency already in `package.json`. Node's standard library covers most small utilities. When you
do add something, update the lockfile normally.

## Validation

Run the project's existing `npm test`, `tsc --noEmit`, and `eslint`. Do not add new security plugins
to the project's lint config as part of a coding task.
