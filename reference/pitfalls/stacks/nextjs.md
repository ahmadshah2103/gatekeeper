# Next.js pitfalls

See [the README](README.md) for how to cite an item and what **Checked by** means.

| ID | Pitfall | Look for | Checked by |
|---|---|---|---|
| PF-NEXTJS-1 | A route handler skips the check its siblings make | A new `route.ts` that awaits `auth()` but not the plan or permission check the handlers beside it await | `gate_check` |
| PF-NEXTJS-2 | A server action with no auth check | A `"use server"` function that writes without checking the session. Every server action is a public POST endpoint | read |
| PF-NEXTJS-3 | A middleware matcher that misses the new path | A new route outside the `matcher` patterns that the auth middleware relies on | read |
| PF-NEXTJS-4 | A row looked up by id alone | `prisma.<model>.findUnique({ where: { id } })` with the id from params and no tenant in the where clause | `SG-RULE-prisma-lookup-by-id-only` |
| PF-NEXTJS-5 | SQL text built from input | `$queryRawUnsafe` or `$executeRawUnsafe` with `${...}` in the text, or a driver `query()` given a template string | `SG-RULE-js-sql-built-from-string` |
| PF-NEXTJS-6 | Stored content rendered as HTML | `dangerouslySetInnerHTML={{ __html: value }}` where the value came from a user and was not sanitized | `SG-RULE-react-html-sink` |
| PF-NEXTJS-7 | A secret written to the console | `console.*` or a logger given a token, key, password or signing secret | `SG-RULE-js-secret-in-log` |
| PF-NEXTJS-8 | A server secret shipped to the browser | A secret under a `NEXT_PUBLIC_` name, or passed as a prop to a `"use client"` component | read |
| PF-NEXTJS-9 | Per-user data cached for everyone | A page or `fetch` that reads the session but renders statically or caches without `no-store`, so one user's data is served to the next | read |
| PF-NEXTJS-10 | A server-side fetch of a caller-chosen URL | A route handler or server component that fetches a URL taken from the request | read |
| PF-NEXTJS-11 | A layout that breaks at narrow widths | Fixed widths, long unbroken strings or tables that overflow at 320 px, and icon buttons with no label | `ux_grid` |
