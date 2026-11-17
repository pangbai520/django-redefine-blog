from django.forms.models import BaseInlineFormSet
from django.utils.translation import gettext_lazy as _

from blog.validators import validate_profile_avatar, validate_theme_image


SAFE_IMAGE_ACCEPT = "image/jpeg,image/png,image/gif,image/webp"
SAFE_IMAGE_VALIDATORS = (validate_profile_avatar, validate_theme_image)


class SafeImageUploadAdminMixin:
    """Limit admin image pickers to the raster formats accepted server-side."""

    def formfield_for_dbfield(self, db_field, request, **kwargs):
        field = super().formfield_for_dbfield(db_field, request, **kwargs)
        image_validator = any(
            validator is candidate
            for validator in db_field.validators
            for candidate in SAFE_IMAGE_VALIDATORS
        )
        if field and image_validator:
            field.widget.attrs["accept"] = SAFE_IMAGE_ACCEPT
        return field


class UniqueLanguageInlineFormSet(BaseInlineFormSet):
    duplicate_message = _("Each language can only be added once.")

    def clean(self):
        super().clean()
        languages = set()
        for form in self.forms:
            data = getattr(form, "cleaned_data", None) or {}
            if data.get("DELETE"):
                continue

            lang = data.get("language_code")
            if not lang:
                continue

            lang = lang.replace("_", "-").lower()
            if lang in languages:
                form.add_error("language_code", self.duplicate_message)
            languages.add(lang)
