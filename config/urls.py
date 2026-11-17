"""
URL configuration for django-redefine-blog.

The `urlpatterns` list routes URLs to views. For more information please see:
    https://docs.djangoproject.com/en/6.0/topics/http/urls/
Examples:
Function views
    1. Add an import:  from my_app import views
    2. Add a URL to urlpatterns:  path('', views.home, name='home')
Class-based views
    1. Add an import:  from other_app.views import Home
    2. Add a URL to urlpatterns:  path('', Home.as_view(), name='home')
Including another URLconf
    1. Import the include() function: from django.urls import include, path
    2. Add a URL to urlpatterns:  path('blog/', include('blog.urls'))
"""

from django.contrib import admin
from django.conf import settings
from django.urls import path, include
from blog.editor_views import (
    editor_image_abandon,
    editor_image_delete,
    image_folder_create,
    image_folder_delete,
    image_folder_rename,
    editor_image_list,
    editor_image_move,
    editor_image_upload,
    markdown_preview,
)

handler404 = "blog.views.page_not_found"

urlpatterns = [
    path("admin/", admin.site.urls),
    path("i18n/", include("django.conf.urls.i18n")),
    path("", include("blog.urls")),
    path("mdeditor/uploads/", editor_image_upload, name="mdeditor_upload"),
    path("mdeditor/preview/", markdown_preview, name="mdeditor_preview"),
    path("mdeditor/images/", editor_image_list, name="mdeditor_image_list"),
    path(
        "mdeditor/images/folders/create/",
        image_folder_create,
        name="mdeditor_image_folder_create",
    ),
    path(
        "mdeditor/images/folders/<int:folder_id>/rename/",
        image_folder_rename,
        name="mdeditor_image_folder_rename",
    ),
    path(
        "mdeditor/images/folders/<int:folder_id>/delete/",
        image_folder_delete,
        name="mdeditor_image_folder_delete",
    ),
    path(
        "mdeditor/images/abandon/",
        editor_image_abandon,
        name="mdeditor_image_abandon",
    ),
    path(
        "mdeditor/images/<int:image_id>/move/",
        editor_image_move,
        name="mdeditor_image_move",
    ),
    path(
        "mdeditor/images/<int:image_id>/delete/",
        editor_image_delete,
        name="mdeditor_image_delete",
    ),
]

if settings.GITHUB_OAUTH_ENABLED:
    urlpatterns.insert(1, path("accounts/", include("allauth.urls")))
