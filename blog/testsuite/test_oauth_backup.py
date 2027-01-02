import tempfile
from pathlib import Path
from unittest import skipUnless
from zipfile import ZipFile

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management.base import CommandError
from django.test import TransactionTestCase, override_settings

from blog.services.backup import export_archive, import_archive


@skipUnless(settings.GITHUB_OAUTH_ENABLED, "GitHub OAuth is disabled")
class OAuthBackupTests(TransactionTestCase):
    def test_restore_bindings(self):
        from allauth.account.models import EmailAddress
        from allauth.socialaccount.models import SocialAccount, SocialApp, SocialToken

        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(override_settings(MEDIA_ROOT=root / "uploads"))
        archive = root / "blog.zip"
        users = get_user_model().objects
        owner = users.create_user("writer", email="writer@example.org")
        account = SocialAccount.objects.create(
            user=owner, provider="github", uid="123", extra_data={"private": "unused-profile"}
        )
        SocialToken.objects.create(account=account, token="unused-token")
        SocialApp.objects.create(provider="github", name="app", client_id="id", secret="unused-secret")
        EmailAddress.objects.create(user=owner, email=owner.email, verified=True, primary=True)
        export_archive(archive)
        with ZipFile(archive) as backup:
            self.assertNotIn(b"unused-", backup.read("data.json"))
        with override_settings(GITHUB_OAUTH_ENABLED=False), self.assertRaisesMessage(CommandError, "GitHub"):
            import_archive(archive, check=True)

        account_id = account.pk
        owner.delete()
        other = users.create_user("other")
        SocialAccount.objects.create(pk=account_id, user=other, provider="github", uid="456")
        for _ in range(2):
            import_archive(archive, replace=True)
            restored = users.get(username="writer")
            self.assertFalse(restored.has_usable_password())
            self.assertTrue(SocialAccount.objects.filter(user=restored, provider="github", uid="123").exists())
            self.assertTrue(EmailAddress.objects.get(user=restored, primary=True).verified)
            self.assertEqual(SocialAccount.objects.get(user=other).uid, "456")
            self.assertFalse(SocialToken.objects.exists())
