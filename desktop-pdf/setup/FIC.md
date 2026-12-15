# Offline setup signing activation

**Prepared configuration only: no Entra change or successful signing is implied.**
The authorized application owner must confirm the new credential is live before anyone
dispatches `offline-setup.yml` with `mode=sign`. PRs and default `mode=build` dispatches do not
run the reusable signing workflow or request OIDC tokens. This workflow never publishes.

## Exact additive delta

Add **one repository-specific flexible FIC** to the existing `4d-windows-signing-github`
application. Its public client/application ID is `baeb21d6-c3d2-4f82-a2bc-7bb81e5ce6f4`;
tenant ID is `6ca416f0-3212-4a05-90a8-6e37f458bd72`.
`offline-setup-fic.json` is the complete new credential body:

```text
claims['sub'] eq 'repo:miyako@1725068/4d-pdf-printer@1436676651:ref:refs/heads/main' and claims['repository_id'] eq '1436676651' and claims['repository_owner_id'] eq '1725068' and claims['job_workflow_ref'] eq 'miyako/4d-windows-signing/.github/workflows/sign-windows.yml@3475605632b06b03289b1aca3bc07bde658a7c8b'
```

Issuer: `https://token.actions.githubusercontent.com`.
Audience: `api://AzureADTokenExchange`. Expression language version: `1`.
No subject wildcard or owner-wide admission is added. A flexible expression is used instead
of a legacy `subject` credential so the immutable reusable-workflow pin is also constrained.

Keep **all existing credentials**, particularly the PDF bundle credential for
`09964a4f21d39f2d2b26b0276e6a52ab22b30bcd`, and the owner-scoped credential, unchanged.
Do not change roles, publisher profile, application secrets, or `release.yml`.
The central policy separately admits only
`miyako/4d-pdf-printer/.github/workflows/offline-setup.yml@refs/heads/main` and the single archive
path `GenericPrintToPDF-setup.exe`. Entra does not constrain that caller path or artifact;
the immutable service enforces them independently.

## Authorized owner procedure

These are **manual owner commands, not commands run by CI or this change**. Use an existing
approved interactive Azure login in the tenant above with permission to manage this
application's credentials. Permission or capacity errors require the owner; do not grant
roles, delete credentials, or broaden another FIC as a workaround.

1. In the existing app registration, verify the client ID and copy its **Object ID** (not its
   client ID or enterprise application's service-principal Object ID). Inventory and save the
   full existing credential list outside disposable worktrees. Follow pagination if present.

   ```powershell
   $applicationObjectId = '<existing app registration Object ID>'
   $uri = "https://graph.microsoft.com/beta/applications/$applicationObjectId/federatedIdentityCredentials"
   $beforePath = Join-Path $env:USERPROFILE "pdf-setup-fic-before-$(Get-Date -Format yyyyMMdd-HHmmss).json"
   az rest --method GET --url $uri --output json > $beforePath
   if ($LASTEXITCODE -ne 0) { throw 'Could not inventory credentials. Stop.' }
   ```

2. Review that inventory and `offline-setup-fic.json`. If an identical credential already
   exists, verify it rather than creating a duplicate. Stop on a conflicting name, unexpected
   configuration, pagination not yet inspected, or the 20-credential capacity limit. Obtain
   explicit approval for this exact additive change before continuing.

3. From the repository root, create **only** the reviewed new credential, using the Graph
   beta endpoint required for application flexible FICs. Do not use the legacy
   `az ad app federated-credential` command.

   ```powershell
   $body = (Resolve-Path -LiteralPath '.\desktop-pdf\setup\offline-setup-fic.json').Path
   az rest --method POST --url $uri --headers 'Content-Type=application/json' --body "@$body"
   if ($LASTEXITCODE -ne 0) { throw 'FIC creation failed. Stop; do not retry blindly.' }
   az rest --method GET --url $uri --output json
   if ($LASTEXITCODE -ne 0) { throw 'FIC read-back failed. Stop.' }
   ```

4. Read back the issuer, audience, complete expression and language version; compare all
   original credential IDs and bodies with the saved inventory. Confirm no existing
   credential changed. Save the new credential ID and independent read-back evidence.
   The owner must report that this exact FIC is live; creation/read-back is not proof of
   a successful Azure token exchange.

5. **Only after that owner confirmation**, record the approved pin in the repository variable:

   ```powershell
   gh variable set OFFLINE_SETUP_FIC_WORKFLOW_SHA --repo miyako/4d-pdf-printer `
       --body 3475605632b06b03289b1aca3bc07bde658a7c8b
   ```

   This is an operator attestation, not a credential or proof of Azure trust. Leaving it
   absent blocks `mode=sign`. A separately authorized signing dispatch must use merged
   `main` and its full `expected_sha`; do not dispatch it as part of this preparation.

## Remaining release gates

The central signed artifact must be bound to the exact unsigned digest, source commit,
run/attempt, signer pin, publisher and timestamp before device use. Preserve its evidence
independently. The build's `offline-clean-prerequisites.json` is only a read-only inventory
of a fresh hosted runner; it is **not** an offline installation result. If unrelated apps
depend on the native framework, the clean-test harness refuses to remove them.

`Test-OfflineCleanInstall.ps1` still requires an actually signed EXE and a suitable disposable
Windows 11 runner with its stated preconditions. No signed clean test or release publication
is authorized by this document. Keep the existing published release and package/data intact.

References: [approved signer change](https://github.com/miyako/4d-windows-signing/pull/99),
[Microsoft flexible-FIC application API](https://learn.microsoft.com/en-us/entra/workload-id/workload-identities-flexible-federated-identity-credentials#application).
