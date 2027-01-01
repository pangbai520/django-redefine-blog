from django.db import migrations, models


def fill_empty_slugs(apps, schema_editor):
    for model, prefix in (("ArticleModel", "article"), ("Category", "category"), ("Tag", "tag")):
        rows = apps.get_model("blog", model).objects.using(schema_editor.connection.alias)
        for pk in rows.filter(slug="").values_list("pk", flat=True):
            slug = f"{prefix}-{pk}"
            suffix = 1
            while rows.filter(slug=slug).exists():
                suffix += 1
                slug = f"{prefix}-{pk}-{suffix}"
            rows.filter(pk=pk).update(slug=slug)


class Migration(migrations.Migration):
    dependencies = [("blog", "0025_publication_history")]

    operations = [
        migrations.RunPython(fill_empty_slugs, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="articlemodel",
            constraint=models.CheckConstraint(condition=~models.Q(slug=""), name="blog_article_slug_nonempty"),
        ),
        migrations.AddConstraint(
            model_name="category",
            constraint=models.CheckConstraint(condition=~models.Q(slug=""), name="blog_category_slug_nonempty"),
        ),
        migrations.AddConstraint(
            model_name="tag",
            constraint=models.CheckConstraint(condition=~models.Q(slug=""), name="blog_tag_slug_nonempty"),
        ),
    ]
