from django.contrib.staticfiles.storage import ManifestStaticFilesStorage


class AdminStaticFilesStorage(ManifestStaticFilesStorage):
    """Version the workbench assets without rewriting the theme's URLs."""

    patterns = ()
    manifest_name = "admin-assets.json"

    def post_process(self, paths, **options):
        assets = {
            name: source for name, source in paths.items()
            if self.clean_name(name).startswith(("css/admin/", "js/admin/"))
        }
        yield from super().post_process(assets, **options)

    def stored_name(self, name):
        # The theme and development servers without collectstatic use plain paths.
        return self.hashed_files.get(self.clean_name(name), name)
