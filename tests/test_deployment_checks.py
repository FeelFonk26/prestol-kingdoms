import unittest
from types import SimpleNamespace
from services.deployment_checks import validate_deployment


def config(**overrides):
    values = dict(ENABLE_PLATFORM_AUTH=True, DATABASE_URL="postgresql+asyncpg://user:pass@localhost/game",
                  PORT=8099, API_BIND_HOST="127.0.0.1", API_ONLY=False, MINI_APP_URL="https://play.example.org/game",
                  VK_COMMUNITY_TOKEN="token", VK_GROUP_ID=123,
                  VK_APP_ID=54935736, VK_APP_SECRET="secret")
    values.update(overrides)
    return SimpleNamespace(**values)


class DeploymentCheckTests(unittest.TestCase):
    def test_valid(self):
        self.assertIsNone(validate_deployment(config()))

    def test_bot_only_role_can_share_world_without_http_listener(self):
        self.assertIsNone(validate_deployment(config(
            BOT_ONLY=True, API_ONLY=False, PORT=0,
            ENVIRONMENT="production",
            EXPECTED_WORLD_ID="20e6f29c-98c9-488c-af1a-851c0dcddaa4",
            MINI_APP_URL="https://prestolkingdoms.duckdns.org/pilot/game",
        )))
        for changed in (
            dict(BOT_ONLY=True, API_ONLY=False, PORT=8099),
            dict(BOT_ONLY=True, API_ONLY=True, PORT=0),
            dict(BOT_ONLY=False, API_ONLY=True, PORT=0),
        ):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                validate_deployment(config(**changed))

    def test_api_only_staging_uses_pilot_path_without_vk_bot_token(self):
        self.assertIsNone(validate_deployment(config(API_ONLY=True, MINI_APP_URL="https://prestolkingdoms.duckdns.org/pilot/game", VK_COMMUNITY_TOKEN="", VK_GROUP_ID=0)))

    def test_production_refuses_missing_or_malformed_world_binding(self):
        valid = "7b746939-ed1c-42cc-a7d5-d5fe1ca74be5"
        self.assertIsNone(validate_deployment(
            config(ENVIRONMENT="production", EXPECTED_WORLD_ID=valid)))
        for value in ("", "pilot", "7b746939ed1c42cca7d5d5fe1ca74be5", None):
            with self.subTest(value=value), self.assertRaisesRegex(RuntimeError, "EXPECTED_WORLD_ID"):
                validate_deployment(config(ENVIRONMENT="production", EXPECTED_WORLD_ID=value))

    def test_legacy_mode_remains_available(self):
        self.assertIsNone(validate_deployment(config(
            ENABLE_PLATFORM_AUTH=False, DATABASE_URL="sqlite:///legacy", PORT=0,
            MINI_APP_URL="https://pikobot-app.pages.dev")))

    def test_unsafe_configurations_fail_before_bot_starts(self):
        for changed in (
            dict(DATABASE_URL="sqlite+aiosqlite:///game.db"),
            dict(PORT=0),
            dict(API_BIND_HOST="0.0.0.0"),
            dict(MINI_APP_URL="https://pikobot-app.pages.dev"),
            dict(MINI_APP_URL="http://play.example.org/game"),
            dict(VK_COMMUNITY_TOKEN="", VK_GROUP_ID=123),
            dict(VK_COMMUNITY_TOKEN="token", VK_GROUP_ID=0),
            dict(VK_APP_ID=0),
            dict(VK_APP_SECRET=""),
        ):
            with self.subTest(changed=changed), self.assertRaises(RuntimeError):
                validate_deployment(config(**changed))
