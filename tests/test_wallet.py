"""Tests for the wallet app (models + WalletService)."""

import pytest

from apps.bridge.commands import BaleCommandHandler
from apps.wallet.models import TransactionType, Wallet, WalletTransaction
from apps.wallet.services import WalletError, WalletService

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def bale_as_active_platform(monkeypatch):
    """These tests drive the Bale handler, so the active platform must be bale."""
    monkeypatch.setenv("ACTIVE_PLATFORM", "bale")


class TestWalletBasics:
    """A wallet is created lazily with a zero balance."""

    def test_wallet_created_on_demand(self) -> None:
        wallet = WalletService.get_wallet(user_id="100", platform="bale")
        assert wallet.balance == 0
        assert wallet.currency == "IRR"
        assert Wallet.objects.filter(user_id="100", platform="bale").count() == 1

    def test_balance_of_creates_wallet(self) -> None:
        assert WalletService.balance_of(user_id="999") == 0
        assert Wallet.objects.filter(user_id="999").exists()

    def test_wallet_is_unique_per_platform(self) -> None:
        WalletService.get_wallet(user_id="1", platform="bale")
        WalletService.get_wallet(user_id="1", platform="telegram")
        assert Wallet.objects.filter(user_id="1").count() == 2

    def test_formatted_balance(self) -> None:
        wallet = WalletService.get_wallet(user_id="5")
        wallet.balance = 50000
        wallet.save()
        assert "50,000" in wallet.formatted_balance


class TestWalletOperations:
    """Deposits, withdrawals and adjustments."""

    def test_deposit_increases_balance(self) -> None:
        txn = WalletService.deposit(user_id="1", amount=1000, description="شارژ")
        assert txn.amount == 1000
        assert txn.type == TransactionType.DEPOSIT
        assert WalletService.balance_of(user_id="1") == 1000

    def test_deposit_accepts_persian_amount_string(self) -> None:
        WalletService.deposit(user_id="1", amount="1,000")
        assert WalletService.balance_of(user_id="1") == 1000

    def test_deposit_rejects_zero(self) -> None:
        with pytest.raises(WalletError):
            WalletService.deposit(user_id="1", amount=0)

    def test_deposit_rejects_garbage(self) -> None:
        with pytest.raises(WalletError):
            WalletService.deposit(user_id="1", amount="abc")

    def test_withdraw_decreases_balance(self) -> None:
        WalletService.deposit(user_id="1", amount=1000)
        WalletService.withdraw(user_id="1", amount=400)
        assert WalletService.balance_of(user_id="1") == 600

    def test_withdraw_more_than_balance_fails(self) -> None:
        WalletService.deposit(user_id="1", amount=100)
        with pytest.raises(WalletError):
            WalletService.withdraw(user_id="1", amount=500)
        assert WalletService.balance_of(user_id="1") == 100

    def test_adjust_can_be_negative(self) -> None:
        WalletService.deposit(user_id="1", amount=1000)
        WalletService.adjust(user_id="1", amount=-250, performed_by="259162804")
        assert WalletService.balance_of(user_id="1") == 750

    def test_transactions_record_balance_after(self) -> None:
        WalletService.deposit(user_id="1", amount=1000)
        WalletService.deposit(user_id="1", amount=500)
        rows = WalletService.history(user_id="1")
        assert [r.balance_after for r in rows] == [1500, 1000]

    def test_history_empty_for_new_user(self) -> None:
        assert WalletService.history(user_id="nobody") == []

    def test_history_respects_limit(self) -> None:
        for i in range(5):
            WalletService.deposit(user_id="1", amount=10, description=str(i))
        assert len(WalletService.history(user_id="1", limit=3)) == 3

    def test_history_is_isolated_per_user(self) -> None:
        WalletService.deposit(user_id="1", amount=10)
        assert WalletService.history(user_id="2") == []

    def test_performed_by_is_stored(self) -> None:
        txn = WalletService.deposit(user_id="1", amount=10, performed_by="259162804")
        assert txn.performed_by == "259162804"

    def test_stats(self) -> None:
        WalletService.deposit(user_id="1", amount=1000)
        WalletService.deposit(user_id="2", amount=500)
        stats = WalletService.stats()
        assert stats["wallets"] == 2
        assert stats["total_balance"] == 1500
        assert stats["transactions"] == 2

    def test_wallet_transactions_related_name(self) -> None:
        txn = WalletService.deposit(user_id="1", amount=10)
        assert WalletTransaction.objects.filter(wallet=txn.wallet).count() == 1
        assert txn.wallet.transactions.count() == 1


class TestWalletCommands:
    """The bot exposes /wallet, /history and the admin-only /deposit."""

    @staticmethod
    def _handler() -> tuple[object, list[str]]:
        handler = BaleCommandHandler.__new__(BaleCommandHandler)
        sent: list[str] = []
        handler.send_message = lambda chat_id, text: sent.append(text)  # type: ignore[method-assign]
        return handler, sent

    def test_wallet_shows_balance(self) -> None:
        """The MENU_V2 wallet dashboard leads with the balance."""
        WalletService.deposit(user_id="77", amount=25000)
        handler, sent = self._handler()
        handler.handle_wallet("1", "77")
        assert "کیف پول" in sent[0]
        assert "25,000" in sent[0]

    def test_history_empty(self) -> None:
        handler, sent = self._handler()
        handler.handle_history("1", "12345")
        assert "هنوز هیچ تراکنشی" in sent[0]

    def test_history_lists_transactions(self) -> None:
        WalletService.deposit(user_id="78", amount=1000, description="شارژ تست")
        handler, sent = self._handler()
        handler.handle_history("1", "78")
        assert "شارژ تست" in sent[0]

    def test_deposit_requires_admin(self) -> None:
        handler, sent = self._handler()
        handler.handle_deposit("1", "999999", "/deposit 77 5000 تست")
        assert "دسترسی" in sent[0]

    def test_deposit_by_main_admin(self) -> None:
        from apps.core.permissions import main_admin_id

        handler, sent = self._handler()
        handler.handle_deposit("1", main_admin_id(), f"/deposit 79 5000 تست {main_admin_id()}")
        assert "✅" in sent[0]
        assert WalletService.balance_of(user_id="79") == 5000

    def test_deposit_usage_message(self) -> None:
        from apps.core.permissions import main_admin_id

        handler, sent = self._handler()
        handler.handle_deposit("1", main_admin_id(), "/deposit")
        assert "نحوه استفاده" in sent[0]

    def test_routed_commands(self) -> None:
        handler, sent = self._handler()
        handler.handle_command("1", "80", "/wallet")
        handler.handle_command("1", "80", "/history")
        assert len(sent) == 2


class TestPermissions:
    """The main admin id is per platform."""

    def test_main_admin_id_is_per_platform(self, monkeypatch) -> None:
        from apps.core.permissions import main_admin_id

        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")
        assert main_admin_id("telegram") == "1008962574"
        assert main_admin_id("bale") == "259162804"

    def test_active_platform_is_honoured(self, monkeypatch) -> None:
        from apps.core.permissions import main_admin_id

        monkeypatch.setenv("ACTIVE_PLATFORM", "bale")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")
        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        assert main_admin_id() == "259162804"

    def test_is_main_admin(self, monkeypatch) -> None:
        from apps.core.permissions import is_main_admin

        monkeypatch.setenv("TELEGRAM_ADMIN_USER_ID", "1008962574")
        monkeypatch.setenv("BALE_ADMIN_USER_ID", "259162804")
        assert is_main_admin("1008962574", "telegram")
        assert is_main_admin("259162804", "bale")
        assert not is_main_admin("1", "telegram")
        # A Bale id must not grant power on Telegram.
        assert not is_main_admin("259162804", "telegram")

    def test_all_permissions_defined(self) -> None:
        from apps.core.permissions import ALL_PERMISSIONS

        assert {"wallet", "stats", "broadcast"} <= set(ALL_PERMISSIONS)
