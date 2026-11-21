from allauth.account.adapter import DefaultAccountAdapter
from allauth.socialaccount.adapter import DefaultSocialAccountAdapter

from .models import SiteConfiguration


class ClosedLocalSignupAdapter(DefaultAccountAdapter):
    """Keep allauth's password signup closed; the blog owns that flow."""

    def is_open_for_signup(self, request):
        return False


class SiteSocialAccountAdapter(DefaultSocialAccountAdapter):
    """Allow new social accounts only while site registration is enabled."""

    def is_open_for_signup(self, request, sociallogin):
        return bool(SiteConfiguration.get_config().comment_registration_enabled)
