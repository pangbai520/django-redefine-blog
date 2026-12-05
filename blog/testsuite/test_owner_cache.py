from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import transaction
from django.test import TransactionTestCase

from blog.services.owner import owner_identity


class OwnerCacheTests(TransactionTestCase):
    def setUp(self):
        cache.clear()
        self.users = get_user_model().objects

    def test_profile_lifecycle(self):
        self.assertEqual(owner_identity(), ("", None))
        with self.assertNumQueries(0):
            self.assertEqual(owner_identity(), ("", None))

        user = self.users.create_superuser("owner")
        profile = user.profile
        profile.display_name = "Owner"
        profile.avatar = "user-avatars/test.png"
        profile.save(update_fields=("display_name", "avatar"))
        self.assertEqual(owner_identity()[0], "Owner")
        with self.assertNumQueries(0):
            self.assertEqual(owner_identity()[1].name, "user-avatars/test.png")

        profile.delete()
        self.assertEqual(owner_identity(), ("", None))

    def test_owner_selection(self):
        first = self.users.create_superuser("first")
        second = self.users.create_superuser("second")
        for owner in (first, second):
            owner.profile.display_name = owner.username
            owner.profile.save(update_fields=("display_name",))
        self.assertEqual(owner_identity()[0], "first")
        first.is_superuser = False
        first.save(update_fields=("is_superuser",))
        self.assertEqual(owner_identity()[0], "second")
        first.is_superuser = True
        first.save(update_fields=("is_superuser",))
        self.assertEqual(owner_identity()[0], "first")
        first.is_active = False
        first.save(update_fields=("is_active",))
        self.assertEqual(owner_identity()[0], "second")
        second.delete()
        self.assertEqual(owner_identity(), ("", None))

    def test_transaction_rollback(self):
        user = self.users.create_superuser("owner")
        self.assertEqual(owner_identity(), ("", None))
        with transaction.atomic():
            profile = user.profile
            profile.display_name = "Uncommitted"
            profile.save(update_fields=("display_name",))
            self.assertEqual(owner_identity()[0], "Uncommitted")
            transaction.set_rollback(True)
        self.assertEqual(owner_identity(), ("", None))
