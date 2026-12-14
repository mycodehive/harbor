# Harbor SSH security

Report security issues privately through [GitHub private vulnerability reporting](https://github.com/mycodehive/harbor/security/advisories/new) when enabled. Otherwise ask for a private contact through the repository without disclosing details. Never post keys, passwords, exports or live server addresses. Include the affected version and OS in a private report.

## Installing a signed release

Clients from 0.1.10 verify a detached Ed25519 signature on the exact SHA256SUMS bytes before offering and downloading an update. They check the versioned package name and the downloaded SHA-256. The installed key is in release_key.py. This does not provide Windows Authenticode or an APT repository signature.

For the first installation, use a trusted copy of this source and its public key. Download SHA256SUMS and SHA256SUMS.sig to the package directory. With Python 3 and cryptography installed, run:

    python3 -I packaging/verify_release.py /path/to/package

Independently verify GitHub build provenance with:

    gh attestation verify /path/to/package --repo mycodehive/harbor --signer-workflow mycodehive/harbor/.github/workflows/release.yml

## Maintainer setup

Create a GitHub Actions environment named release, restrict deployments to main and configure reviewer protection. Register the Base64 encoding of the 32-byte Ed25519 seed as the environment secret HARBOR_SIGNING_KEY. Keep the seed outside source and build directories. Only the release job receives it for the signing step. Use an authenticated GitHub CLI on the signing workstation:

    gh secret set HARBOR_SIGNING_KEY --env release --repo mycodehive/harbor < ~/.local/share/harbor-release/ed25519.b64

Keep an offline encrypted backup. Protect main, require review of workflow and signer changes, enable private vulnerability reporting and secret scanning in repository settings. The signing job checks the signature against the pinned public key before publication. Missing or mismatched keys fail closed. A planned rotation requires a final release signed by the old key shipping the next public key. If compromised, revoke the secret and distribute a newly trusted client independently.

CodeQL analyzes Python, C and workflows. Dependency review runs on pull requests and Dependabot checks weekly. These workflows require GitHub Actions and the corresponding security features. They do not replace an independent audit.
