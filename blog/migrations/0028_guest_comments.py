from django.db import migrations


def merge_settings(apps, schema_editor):
    sites = apps.get_model("blog", "SiteConfiguration").objects.using(schema_editor.connection.alias)
    # Requiring sign-in always took precedence, even when both boxes were checked.
    sites.filter(comment_require_login=True).update(comment_allow_guest=False)


def restore_settings(apps, schema_editor):
    sites = apps.get_model("blog", "SiteConfiguration").objects.using(schema_editor.connection.alias)
    sites.filter(comment_allow_guest=False).update(comment_require_login=True)


class Migration(migrations.Migration):
    dependencies = [("blog", "0027_article_draft")]

    operations = [
        migrations.RunPython(merge_settings, restore_settings),
        migrations.RemoveField(model_name="siteconfiguration", name="comment_require_login"),
    ]
