from urllib.parse import urlencode

from django import template
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from blog.models import ArticleModel, Comment, SiteConfiguration, TrafficModel


register = template.Library()

GROUPS = (
    ("creation", _("Daily creation"), (
        "articlemodel", "essay", "standalonepage", "editorimage", "editorimagefolder",
    )),
    ("interaction", _("Interaction and comments"), ("comment", "commentbadge")),
    ("sections", _("Sections and page content"), (
        "category", "tag", "menulink", "friendlink", "friendcategory", "bookmark",
        "bookmarkcategory", "masonryimage", "audiotrack",
    )),
    ("appearance", _("Appearance and site settings"), (
        "siteconfiguration", "font", "embedprovider", "commentemojipack",
        "commentemoji", "commentgifsource", "articleratingemoji",
    )),
    ("audit", _("System details and audit"), (
        "commentlike", "commentnotification", "commentbadgeassignment",
    )),
    ("security", _("Security, statistics and permissions"), (
        "trafficmodel", "adminloginrecord", "articlereactionvote", "userprofile",
        "auth.user", "auth.group",
    )),
)

QUICK_ACTIONS = (
    ("articlemodel", "add_url", _("Add article")),
    ("essay", "add_url", _("Add short post")),
    ("comment", "admin_url", _("Review comments")),
    ("editorimage", "admin_url", _("Image library")),
    ("siteconfiguration", "admin_url", _("Site appearance")),
    ("standalonepage", "add_url", _("Add standalone page")),
)
PENDING = {"is_approved__exact": 0}
ACTIVE = {"is_active__exact": 1}


def _available_models(apps):
    return {
        f"{app['app_label']}.{model['object_name'].lower()}": model.copy()
        for app in apps
        for model in app["models"]
    }


@register.simple_tag(takes_context=True)
def admin_groups(context):
    models = _available_models(context.get("available_apps", ()))
    path = context["request"].path
    for model in models.values():
        url = model["admin_url"] or model["add_url"]
        model["navigation_url"] = url
        model["current"] = bool(url and path.startswith(url))
    groups = []
    for key, label, names in GROUPS:
        entries = []
        for name in names:
            model = models.pop(name if "." in name else f"blog.{name}", None)
            if model is not None:
                entries.append(model)
        if entries:
            groups.append({
                "key": key, "label": label, "models": entries,
                "collapsed": key in {"audit", "security"},
                "sidebar_open": key == "creation" or any(m["current"] for m in entries),
            })
    if models:
        groups.append({
            "key": "other", "label": _("Other models"),
            "models": list(models.values()), "collapsed": True,
            "sidebar_open": any(model["current"] for model in models.values()),
        })
    return groups


def _filtered(url, params):
    return f"{url}?{urlencode(params)}"


@register.simple_tag(takes_context=True)
def admin_workbench(context):
    models = _available_models(context.get("available_apps", ()))

    def model_url(name, kind="admin_url"):
        return models.get(f"blog.{name}", {}).get(kind)

    metrics = []
    if url := model_url("articlemodel"):
        now = timezone.now()
        metrics.extend((
            {
                "label": _("Published"),
                "value": ArticleModel.objects.filter(
                    is_published=True, created_at__lte=now
                ).count(),
                "url": _filtered(url, {
                    "is_published__exact": 1, "created_at__lte": now.isoformat(),
                }),
            },
            {
                "label": _("Drafts"),
                "value": ArticleModel.objects.filter(is_published=False).count(),
                "url": _filtered(url, {"is_published__exact": 0}),
            },
        ))
    if url := model_url("comment"):
        metrics.append({
            "label": _("Pending review"),
            "value": Comment.objects.filter(is_approved=False).count(),
            "url": _filtered(url, PENDING),
        })
    if url := model_url("trafficmodel"):
        today = timezone.localdate()
        metrics.append({
            "label": _("Visits today"),
            "value": TrafficModel.objects.filter(created_at__date=today).count(),
            "url": _filtered(url, {
                "created_at__year": today.year,
                "created_at__month": today.month,
                "created_at__day": today.day,
            }),
        })
    active = None
    if url := model_url("siteconfiguration"):
        active = SiteConfiguration.objects.filter(is_active=True).first()
        metrics.append({
            "label": _("Active configuration"),
            "value": active.config_name if active else _("None available"),
            "url": _filtered(url, ACTIVE),
        })

    shortcuts = []
    for name, kind, label in QUICK_ACTIONS:
        if url := model_url(name, kind):
            if name == "comment":
                url = _filtered(url, PENDING)
            elif name == "siteconfiguration" and active:
                url = reverse(
                    "admin:blog_siteconfiguration_change",
                    args=(active.pk,),
                    current_app=context["request"].current_app,
                )
            shortcuts.append({"key": name, "label": label, "url": url})

    return {"metrics": metrics, "shortcuts": shortcuts}
