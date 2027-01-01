---
name: deploy-labs
description: Deploy the labs environment to AWS via GitHub Actions. Use when the user wants to deploy, release, or push changes to the labs environment.
---

# Deploy Labs Environment

## Repository & Workflow

- **Repo**: `dimagi-internal/connect-labs`
- **Branch**: `main`
- **Workflow**: `Deploy to AWS Labs`

## Deploy Command

```powershell
gh workflow run "Deploy to AWS Labs" -R dimagi-internal/connect-labs --ref main -f run_migrations=false
```

With migrations:

```powershell
gh workflow run "Deploy to AWS Labs" -R dimagi-internal/connect-labs --ref main -f run_migrations=true
```

The run's `Main's tests passed` job refuses a commit whose tests fail on `main` and names the run: fix `main` and deploy again.
It may start CI and wait about 5 minutes. Only for an emergency: `-f skip_tests_reason='<why it cannot wait>'`.

## Monitor Progress

```powershell
gh run list -R dimagi-internal/connect-labs --workflow="Deploy to AWS Labs" --limit 1
gh run watch -R dimagi-internal/connect-labs <run_id>
```

## Pre-Deploy Checklist

1. Ensure changes are committed and pushed to `main`
2. Push to origin: `git push origin main`
