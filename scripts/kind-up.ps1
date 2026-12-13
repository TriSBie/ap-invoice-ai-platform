# Bring finance-ai-lab up on a local kind cluster (K2, PRD-002 infra track).
#
# What it does, in order:
#   1. Builds the two local images (app + portal) and loads them into kind.
#   2. Creates/reuses the kind cluster (single node: rollout/restart proof,
#      NOT high availability).
#   3. Installs ONE Secret (finance-ai-lab-secrets) built from the repo-local
#      .env where present, otherwise freshly generated values. Values are
#      never printed and never committed; re-running reuses the cluster's
#      existing secret values so the Postgres password stays stable.
#   4. Deletes any previous migrate Job (Job pod templates are immutable),
#      applies the Kustomize overlay, waits for the migration Job to
#      COMPLETE, and only then waits for the deployments to roll out.
#
# Access afterwards (loopback only, nothing is exposed on a NodePort):
#   kubectl port-forward svc/finance-ai-lab-portal 3000:3000 -n finance-ai-lab
#   -> http://127.0.0.1:3000  (lab users: see apps/portal-bff/README.md)
# Tear down completely (destroys the kind node and its volumes):
#   kind delete cluster --name finance-ai-lab
#
# Requires: docker, kind, kubectl on PATH. No cloud resources, no paid APIs:
# the cluster runs AI_PROVIDER=local from the ConfigMap.

[CmdletBinding()]
param(
    [string]$ClusterName = "finance-ai-lab",
    [switch]$RecreateCluster
)

$ErrorActionPreference = "Stop"
# Native tools (docker/kubectl) write progress to stderr; on Windows PowerShell
# 5.1 that would otherwise become a terminating NativeCommandError. We check
# $LASTEXITCODE explicitly after every native call instead.
$PSNativeCommandUseErrorActionPreference = $false
$Namespace = "finance-ai-lab"
$Root = Split-Path -Parent $PSScriptRoot

function Assert-LastExit([string]$What) {
    if ($LASTEXITCODE -ne 0) {
        throw "$What failed with exit code $LASTEXITCODE"
    }
}

function Invoke-Native([string]$File, [string[]]$Arguments) {
    # Run a native tool whose progress output goes to stderr without letting
    # ErrorActionPreference=Stop turn that into a terminating error (PS 5.1).
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        & $File @Arguments
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0) {
        throw "$File $($Arguments[0]) failed with exit code $code"
    }
}

function Require-Tool([string]$Name, [string]$Hint) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Missing required tool '$Name'. $Hint"
    }
}

function Read-LocalEnv([string]$Path) {
    $map = @{}
    if (Test-Path -LiteralPath $Path) {
        foreach ($line in Get-Content -LiteralPath $Path) {
            $trimmed = $line.Trim()
            if (-not $trimmed -or $trimmed.StartsWith("#") -or -not $trimmed.Contains("=")) {
                continue
            }
            $idx = $trimmed.IndexOf("=")
            $map[$trimmed.Substring(0, $idx).Trim()] = $trimmed.Substring($idx + 1).Trim()
        }
    }
    return $map
}

function New-HexSecret([int]$ByteCount = 24) {
    $buffer = New-Object byte[] $ByteCount
    [System.Security.Cryptography.RandomNumberGenerator]::Create().GetBytes($buffer)
    return -join ($buffer | ForEach-Object { $_.ToString("x2") })
}

function Get-ExistingSecretValues {
    # Reuse values already installed in the cluster so re-runs are stable
    # (in particular the Postgres password must not rotate under a live PVC).
    $values = @{}
    $prev = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $raw = kubectl get secret finance-ai-lab-secrets -n $Namespace `
            -o jsonpath="{.data}" 2>$null
        $code = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prev
    }
    if ($code -ne 0 -or -not $raw) {
        return $values
    }
    $parsed = $raw | ConvertFrom-Json
    foreach ($prop in $parsed.PSObject.Properties) {
        $values[$prop.Name] = [System.Text.Encoding]::UTF8.GetString(
            [System.Convert]::FromBase64String($prop.Value)
        )
    }
    return $values
}

function Resolve-Value([hashtable]$Existing, [hashtable]$LocalEnv, [string]$Key, [int]$MinLength = 32) {
    if ($Existing.ContainsKey($Key) -and $Existing[$Key].Length -ge $MinLength) {
        return $Existing[$Key]
    }
    if ($LocalEnv.ContainsKey($Key) -and $LocalEnv[$Key].Length -ge $MinLength) {
        return $LocalEnv[$Key]
    }
    return New-HexSecret 24
}

Push-Location -LiteralPath $Root
try {
    Require-Tool "docker" "Install Docker Desktop first."
    Require-Tool "kind" "Install kind: https://kind.sigs.k8s.io/docs/user/quick-start/"
    Require-Tool "kubectl" "Install kubectl: https://kubernetes.io/docs/tasks/tools/"

    Write-Host "==> Building local images"
    Invoke-Native docker @("build", "-t", "finance-ai-lab:local", ".")
    Invoke-Native docker @("build", "-f", "apps/portal-bff/Dockerfile", "-t", "finance-ai-lab-portal:local", "apps")

    Write-Host "==> Ensuring kind cluster '$ClusterName'"
    $clusters = @()
    $prevPref = $ErrorActionPreference
    $ErrorActionPreference = "Continue"
    try {
        $clusterOut = kind get clusters 2>$null
        $clusterCode = $LASTEXITCODE
    }
    finally {
        $ErrorActionPreference = $prevPref
    }
    if ($clusterCode -eq 0 -and $clusterOut) {
        $clusters = @($clusterOut)
    }
    if ($clusters -contains $ClusterName -and $RecreateCluster) {
        Invoke-Native kind @("delete", "cluster", "--name", $ClusterName)
        $clusters = @()
    }
    if (-not ($clusters -contains $ClusterName)) {
        Invoke-Native kind @("create", "cluster", "--name", $ClusterName, "--wait", "180s")
    }
    kubectl config use-context "kind-$ClusterName" | Out-Null
    Invoke-Native kind @("load", "docker-image", "finance-ai-lab:local", "finance-ai-lab-portal:local", "--name", $ClusterName)

    Write-Host "==> Installing namespace + secret (values never printed)"
    $localEnv = Read-LocalEnv (Join-Path $Root ".env")
    $existing = Get-ExistingSecretValues
    $n8nKey = Resolve-Value $existing $localEnv "N8N_API_KEY"
    $portalKey = Resolve-Value $existing $localEnv "PORTAL_API_KEY"
    while ($portalKey -eq $n8nKey) {
        $portalKey = New-HexSecret 24
    }
    $sessionSecret = Resolve-Value $existing $localEnv "SESSION_SECRET"
    if ($existing.ContainsKey("POSTGRES_PASSWORD")) {
        $pgPassword = $existing["POSTGRES_PASSWORD"]
    }
    elseif ($localEnv.ContainsKey("CLUSTER_PG_PASSWORD") -and $localEnv["CLUSTER_PG_PASSWORD"]) {
        $pgPassword = $localEnv["CLUSTER_PG_PASSWORD"]
    }
    else {
        $pgPassword = New-HexSecret 24
    }
    $databaseUrl = "postgresql://finance_app:${pgPassword}@finance-ai-lab-postgres:5432/finance_ai_lab"

    kubectl create namespace $Namespace --dry-run=client -o yaml | kubectl apply -f -
    Assert-LastExit "namespace apply"
    kubectl create secret generic finance-ai-lab-secrets -n $Namespace `
        --from-literal=N8N_API_KEY=$n8nKey `
        --from-literal=PORTAL_API_KEY=$portalKey `
        --from-literal=SESSION_SECRET=$sessionSecret `
        --from-literal=POSTGRES_USER=finance_app `
        --from-literal=POSTGRES_PASSWORD=$pgPassword `
        --from-literal=POSTGRES_DB=finance_ai_lab `
        --from-literal=DATABASE_URL=$databaseUrl `
        --dry-run=client -o yaml | kubectl apply -f -
    Assert-LastExit "secret apply"

    Write-Host "==> Applying stack in dependency order (DB -> migration Job -> workloads)"
    # Kubernetes has no depends_on: bring Postgres/Redis up and wait before
    # the migration Job starts, otherwise the Job races DB startup and fails.
    Invoke-Native kubectl @("apply", "-f", "deploy/k8s/base/configmap.yaml", "-f", "deploy/k8s/base/postgres.yaml", "-f", "deploy/k8s/base/redis.yaml", "-n", $Namespace)
    Invoke-Native kubectl @("rollout", "status", "statefulset/finance-ai-lab-postgres", "-n", $Namespace, "--timeout=300s")
    Invoke-Native kubectl @("rollout", "status", "deployment/finance-ai-lab-redis", "-n", $Namespace, "--timeout=300s")
    kubectl delete job finance-ai-lab-migrate -n $Namespace --ignore-not-found | Out-Null
    Invoke-Native kubectl @("apply", "-f", "deploy/k8s/base/migrate-job.yaml", "-n", $Namespace)
    # Wait on the Job's Pod phase, not the Job object: this kind cluster
    # garbage-collects the Job right after completion, so
    # "wait --for=condition=complete" can miss it and report NotFound.
    $migrateDeadline = (Get-Date).AddSeconds(600)
    $migrateState = ""
    while ((Get-Date) -lt $migrateDeadline) {
        $prevPref = $ErrorActionPreference
        $ErrorActionPreference = "Continue"
        try {
            $podPhase = kubectl get pods -n $Namespace -l "job-name=finance-ai-lab-migrate" `
                -o jsonpath="{.items[0].status.phase}" 2>$null
        }
        finally {
            $ErrorActionPreference = $prevPref
        }
        if ($podPhase -eq "Succeeded") {
            $migrateState = "Succeeded"
            break
        }
        if ($podPhase -eq "Failed") {
            $migrateState = "Failed"
            break
        }
        Start-Sleep -Seconds 3
    }
    if ($migrateState -ne "Succeeded") {
        kubectl logs -n $Namespace -l "job-name=finance-ai-lab-migrate" --tail=30
        throw "Migration Job did not succeed (last pod phase: $migrateState)"
    }
    Invoke-Native kubectl @("apply", "-k", "deploy/k8s/overlays/local")

    foreach ($workload in @(
        "statefulset/finance-ai-lab-postgres",
        "deployment/finance-ai-lab-redis",
        "deployment/finance-ai-lab-api",
        "deployment/finance-ai-lab-erp-worker",
        "deployment/finance-ai-lab-portal"
    )) {
        Invoke-Native kubectl @("rollout", "status", $workload, "-n", $Namespace, "--timeout=300s")
    }

    Write-Host ""
    Write-Host "Stack is up in namespace '$Namespace'. Pods:"
    kubectl get pods,svc -n $Namespace
    Write-Host ""
    Write-Host "Portal (loopback only):  kubectl port-forward svc/finance-ai-lab-portal 3000:3000 -n $Namespace"
    Write-Host "Then open http://127.0.0.1:3000 and sign in with a lab user (see apps/portal-bff/README.md)."
    Write-Host "Tear down everything:     kind delete cluster --name $ClusterName"
}
finally {
    Pop-Location
}
