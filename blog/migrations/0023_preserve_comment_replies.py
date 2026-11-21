from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("blog", "0022_siteconfiguration_comment_page_size")]

    operations = [
        # Older releases also created these rows for suspended accounts on resend.
        # Preserve historical rows for review without granting a new activation.
        migrations.AddField(
            model_name="pendingregistration", name="activation_allowed",
            field=models.BooleanField(default=False),
        ),
        migrations.AlterField(
            model_name="comment",
            name="parent",
            field=models.ForeignKey(
                to="blog.comment", on_delete=models.SET_NULL,
                related_name="replies", null=True, blank=True,
            ),
        ),
    ]
