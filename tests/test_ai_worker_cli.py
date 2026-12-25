"""AI worker CLI配置测试，不调用模型API。"""
import json

from backend.ai.worker_cli import _price_table, main


def test_price_table_requires_explicit_provider_model_prices():
    env = {
        "OPENAI_MODEL": "gpt-test",
        "OPENAI_INPUT_PRICE_PER_MILLION_USD": "2.5",
        "OPENAI_OUTPUT_PRICE_PER_MILLION_USD": "10",
        "DEEPSEEK_MODEL": "deepseek-test",
        "DEEPSEEK_INPUT_PRICE_PER_MILLION_USD": "0.5",
        "MOONSHOT_MODEL": "kimi-k3.1-pro",
        "MOONSHOT_INPUT_PRICE_PER_MILLION_USD": "2",
        "MOONSHOT_OUTPUT_PRICE_PER_MILLION_USD": "10",
    }
    table = _price_table(env, "openai", "deepseek")
    # Kimi pricing is added only when the router explicitly selects it.
    kimi_table = _price_table(env, "kimi", "")
    assert table["openai"]["gpt-test"] == {
        "input_per_million_usd": "2.5",
        "output_per_million_usd": "10",
    }
    assert "deepseek" not in table
    assert kimi_table["kimi"]["kimi-k3.1-pro"] == {
        "input_per_million_usd": "2",
        "output_per_million_usd": "10",
    }


def test_cli_is_disabled_by_default(monkeypatch, capsys):
    monkeypatch.delenv("AI_ENABLED", raising=False)
    assert main() == 0
    assert json.loads(capsys.readouterr().out) == {"status": "disabled"}
