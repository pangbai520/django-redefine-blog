# Django Admin

Most of the blog can be maintained without touching Python or template files.
After creating a superuser, open `/admin/`.

## First setup

Start with **Site configurations**. The active configuration controls the site
name, colours, home banner, sidebar, comments, footer and the optional pages.
There must always be one configuration, and only one can be active.

The other pages are ordinary content tables:

- **Articles**, **Categories** and **Tags** contain the blog itself.
- **Menu links** build the navigation bar and sidebar menus.
- **Friend links**, **Bookmarks**, **Essays** and **Masonry images** feed their
  matching public pages.
- **Audio tracks**, **Fonts** and the comment asset tables are optional.

Settings are grouped under **General**, **Appearance**, **Articles**, **Comments**
and **More settings**. Press Ctrl+K (Cmd+K on macOS) to search across all groups.
Clear the search to return to the group you were editing.

## Publishing

Use **Page preview** to check the current form in the article theme in a new tab.
Previewing leaves the article and its view count unchanged. Comments and reactions
are disabled there. Close the tab to continue editing.

**Save draft** keeps the article private and opens it for further editing.
Choose **Publish** to go live, or enter a future publication date and choose
**Schedule**. On an existing post, **Move to drafts** saves the current changes
and takes the post offline or cancels its schedule.

Automatic recovery copies stay in this browser for up to three days.

The article list has bulk actions for publishing, withdrawing and changing the
comment switch. Search and date navigation are usually quicker than editing
posts one by one.

### Scheduling and version history

The publication date controls when an article becomes public. Scheduled
articles appear in their own list filter. The outdated-content reminder only
shows a notice to readers. It does not withdraw the article.

Open **History** on an article to load one of its last ten public text versions.
Review the title, excerpt and Markdown, then save to apply them. Links, dates,
categories, cover and publication settings stay as they are. Old versions start
accumulating after the migration. Deleting the article deletes its history.

Visibility is time-based. If extensions listen for scheduled publication events,
run `python manage.py dispatch_publications` every minute from the application
environment. This command is only needed for extension notifications.

## Embedded players

Raw `iframe` markup is removed unless its source matches an enabled **Trusted
embed provider**. Add the exact host and the narrowest useful path in the
admin, then paste the provider's normal embed code into an article or a custom
page. For example, Bilibili can use `player.bilibili.com` with
`/player.html`; YouTube can use `www.youtube.com` with `/embed/`.

Only HTTPS URLs are accepted. Wildcard hosts, arbitrary ports, inline styles,
scripts and `srcdoc` are discarded. Add each alternate host as a separate
provider instead of widening an existing rule.

## Comments

Pending comments can be approved from the list page. Only one comment can be
pinned on each article. Comment deletion and pinning use Django's normal model
permissions, so a staff account does not automatically receive every moderation
action.

The **Blogger** badge is created with the optional demo configuration and is assigned
to superusers automatically. Badge colours may either follow the active theme
or use an explicit colour.

Traffic records are read-only in the admin. They are useful for a quick check,
not a replacement for a full analytics service.
