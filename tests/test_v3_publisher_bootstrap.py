from pathlib import Path


BOOTSTRAP = Path(__file__).resolve().parents[1] / "scripts" / "bootstrap-vps-binance-v3-publisher.sh"


def test_publisher_gets_execute_only_traversal_on_each_webroot_ancestor():
    script = BOOTSTRAP.read_text(encoding="utf-8")
    assert '("/var/www/paperharbor", "root", "caddy", 0o750)' in script
    assert '("/var/www/paperharbor/research", "root", "caddy", 0o770)' in script
    assert "setfacl -m u:binance-v3-publisher:--x /var/www/paperharbor\n" in script
    assert "setfacl -m u:binance-v3-publisher:--x /var/www/paperharbor/research" in script


def test_publisher_does_not_receive_webroot_group_membership_or_parent_write_access():
    script = BOOTSTRAP.read_text(encoding="utf-8")
    assert "useradd --system --gid binance-v3-publisher" in script
    assert "usermod -aG caddy" not in script
    assert "chmod 777 /var/www/paperharbor" not in script
    assert "u:binance-v3-publisher:rwx /var/www/paperharbor" not in script
