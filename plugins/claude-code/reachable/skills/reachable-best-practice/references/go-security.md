# go-security

Load when writing Go.

## Process execution

```go
// risky — a shell parses the whole string
exec.Command("sh", "-c", "tar xf "+name)

// preferred — arguments stay separate
if strings.HasPrefix(name, "-") || !safeName.MatchString(name) {
    return errors.New("refused argument")
}
ctx, cancel := context.WithTimeout(ctx, tarTimeout)
defer cancel()
exec.CommandContext(ctx, "tar", "xf", name)
```

`exec.Command` does not use a shell unless you invoke one. A fixed program found the way the original code found it (a PATH lookup or a
path from configuration, never a hard-coded absolute path),
every input-derived argument checked against a strict pattern, any argument starting with `-`
refused (argument injection), and a timeout from the project's configuration on the context.

## SQL

```go
// risky
db.Query("SELECT * FROM users WHERE email = '" + email + "'")

// preferred
db.QueryContext(ctx, "SELECT * FROM users WHERE email = $1", email)
```

`fmt.Sprintf` into a query string is the same defect. Identifiers cannot be bound — map
dynamic column or table names through an explicit permitted set.

## Filesystem

```go
// risky
os.Open(filepath.Join(base, name))

// preferred — resolve the real path (errors fail closed); then contain; then open
realBase, err := filepath.EvalSymlinks(base)
if err != nil {
    return err
}
realTarget, err := filepath.EvalSymlinks(filepath.Join(realBase, name))
if err != nil {
    return err
}
rel, err := filepath.Rel(realBase, realTarget)
if err != nil || rel == ".." || strings.HasPrefix(rel, ".."+string(os.PathSeparator)) {
    return errors.New("path escapes base")
}
f, err := os.Open(realTarget)
if err != nil {
    return err
}
```

`filepath.Join`, `Clean` and `Abs` work on the string only: they collapse `..` but a symlink
inside `base` still leaves it. `EvalSymlinks` resolves links (for a file you are about to create,
resolve its parent directory), and the `Rel` check on the resolved paths enforces containment. On
Go 1.24+, `os.Root` gives containment directly where available.

**Never discard errors from `Abs`, `EvalSymlinks`, or open with `_` on a security path.**

## HTML output

```go
// risky
fmt.Fprintf(w, "<div>%s</div>", comment)
template.HTML(userInput)          // asserts "this is safe HTML"

// preferred
tmpl := template.Must(template.New("c").Parse(`<div>{{.}}</div>`))  // html/template
tmpl.Execute(w, comment)
```

`html/template` escapes context-aware; `text/template` does not. Never construct
`template.HTML` / `JS` / `URL` from input.

## HTTP handlers

- Authorization inside the handler, scoped to the object (tenant/owner in the query).
- `http.MaxBytesReader` on bodies; `DisallowUnknownFields` when the shape is fixed.
- Set server timeouts — zero means no timeout.
- Generic client errors; no internal error text to clients.
- `http.ServeFile` with a request-derived path needs the containment check above.

## Outbound requests and SSRF

Never use `http.DefaultClient` for input-influenced URLs — no timeout. Explicit
`Timeout`, and a `CheckRedirect` that returns an error. The host comes from a
fixed map/set in the sending function and the URL is built from that entry
(`core-security.md` §6); a format check or a dialer deny-list is not the fix.
Never `InsecureSkipVerify: true`.

## Errors must fail closed

```go
// risky — error becomes allow
allowed, err := authz.Check(ctx, user, res)
if err != nil {
    allowed = true
}

// preferred
allowed, err := authz.Check(ctx, user, res)
if err != nil {
    return err
}
```

## Cryptography and randomness

`crypto/rand`, never `math/rand`, for tokens/IDs/nonces/salts.
`subtle.ConstantTimeCompare` for secrets. bcrypt/argon2 for passwords. Prefer AEAD.

## Concurrency

A data race on authz, tokens, or cached identity is a security bug. `go test -race`.

## Validation

`go build ./...`, `go vet ./...`, `go test -race ./...`, plus the project's
`golangci-lint` if present. Do not add new linters as part of a coding task.
