"""Contracts shared by the blog, its private deployment and the demo."""

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import TestCase
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import urlsafe_base64_encode

from blog.models import ArticleModel, Comment, PendingRegistration, SiteConfiguration
from blog.services.tokens import registration_token_generator


class ReleaseSecurityTests(TestCase):
    def setUp(self):
        self.site = SiteConfiguration.objects.create(
            config_name="Review", is_active=True, comment_enabled=True,
            comment_system="internal", comment_auto_approve=True,
        )
        self.author = get_user_model().objects.create_user("test-author", password="test-only")

    def test_legacy_grant(self):
        self.author.is_active = False
        self.author.save(update_fields=["is_active"])
        pending = PendingRegistration.objects.create(user=self.author, activation_allowed=False)
        url = reverse("comment_verify", args=[urlsafe_base64_encode(force_bytes(self.author.pk)),
                                               registration_token_generator.make_token(self.author)])
        self.assertEqual(self.client.get(url).status_code, 400)
        self.assertEqual(self.client.post(url).status_code, 400)
        self.client.post(reverse("comment_login"), {"username": self.author.username, "password": "test-only"})
        pending.refresh_from_db()
        self.author.refresh_from_db()
        self.assertFalse(pending.activation_allowed)
        self.assertFalse(self.author.is_active)

    def test_suspended_staff(self):
        self.author.is_active = False
        self.author.is_staff = True
        self.author.save(update_fields=["is_active", "is_staff"])
        self.client.post(reverse("comment_login"), {"username": self.author.username, "password": "test-only"})
        self.assertFalse(PendingRegistration.objects.filter(user=self.author).exists())
        self.author.refresh_from_db()
        self.assertFalse(self.author.is_active)

    def test_reply_survives(self):
        article = ArticleModel.objects.create(title="Discussion", slug="discussion", content="Body")
        parent = Comment.objects.create(article=article, author=self.author, content="Root")
        reply = Comment.objects.create(article=article, parent=parent, content="Reply")
        self.client.force_login(self.author)
        response = self.client.post(reverse("comment_delete", args=[parent.pk]))
        self.assertEqual(response.status_code, 200)
        reply.refresh_from_db()
        self.assertIsNone(reply.parent_id)
        self.assertEqual(reply.content, "Reply")

    def test_readonly_admin(self):
        self.author.is_staff = True
        self.author.save(update_fields=["is_staff"])
        self.author.user_permissions.add(Permission.objects.get(codename="view_articlemodel"))
        article = ArticleModel.objects.create(title="Draft", slug="draft", content="Body", is_published=False)
        self.client.force_login(self.author)
        url = reverse("admin:blog_articlemodel_changelist")
        self.client.post(url, {"action": "publish_articles", "_selected_action": [article.pk]})
        article.refresh_from_db()
        self.assertFalse(article.is_published)
