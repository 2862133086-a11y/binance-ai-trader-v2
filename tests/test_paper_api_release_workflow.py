from pathlib import Path


def test_paper_api_release_workflow_is_manual_and_uses_two_protected_environments():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/vps-paper-api-release.yml").read_text(encoding="utf-8")
    assert "workflow_dispatch:" in workflow
    assert "confirm_production_deploy" in workflow
    assert "default: false" in workflow
    assert "inputs.confirm_production_deploy == true" in workflow
    assert "environment: paper-api-release" in workflow
    assert "environment: paper-api-deploy" in workflow
    assert "needs: build-and-verify" in workflow
    assert "GITHUB_WORKFLOW_REF" in workflow
    assert "refs/heads/main" in workflow
    assert "PAPER_API_RELEASE_SIGNING_PRIVATE_KEY" in workflow


def test_paper_api_deploy_workflow_uses_pinned_host_and_fixed_receiver_commands():
    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github/workflows/vps-paper-api-release.yml").read_text(encoding="utf-8")
    assert "PAPER_API_DEPLOY_KNOWN_HOSTS" in workflow
    assert "StrictHostKeyChecking=yes" in workflow
    assert "GlobalKnownHostsFile=/dev/null" in workflow
    assert 'ssh "${ssh_args[@]}" "paper-api-deploy@$PAPER_API_DEPLOY_HOST" prepare-paper-api' in workflow
    assert 'ssh "${ssh_args[@]}" "paper-api-deploy@$PAPER_API_DEPLOY_HOST" activate-paper-api' in workflow
    assert "ssh-keyscan" not in workflow
    assert "scp " not in workflow
    assert "ForwardAgent=no" in workflow
    assert "ClearAllForwardings=yes" in workflow
