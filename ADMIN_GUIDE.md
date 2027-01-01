# Django Admin

After creating a superuser, open `/admin/`.

## First setup

Start with **Site configurations**. The active configuration controls the site
name, colours, home banner, sidebar, comments, footer and the optional pages.
There must always be one configuration, and only one can be active.

Press Ctrl+K (Cmd+K on macOS) to search all five groups of settings. Clear
the search to go back to the group you had open.

The other pages are ordinary content tables:

- **Articles**, **Categories** and **Tags** contain the blog itself.
- **Menu links** build the navigation bar and sidebar menus.
- **Friend links**, **Bookmarks**, **Essays** and **Masonry images** feed their
  matching public pages.
- **Audio tracks**, **Fonts** and the comment asset tables are optional.

Press Ctrl+K (Cmd+K on macOS) to search the admin menu and Enter to open the first match.
In site settings this shortcut searches the settings. The **Columns** menu remembers your
article and comment table preferences in this browser. The article ratings table summarizes
votes matching the active filters. Expand the totals or scroll down for individual votes.

## Articles

**Save draft** adds the article to the admin list and leaves it open for editing. The **Draft box** holds unsaved edits separately under your account for three days. Open it from the article list or editor to resume on another device. When upgrading, open the article list in the original browser to transfer unexpired browser drafts associated with your account. Run `python manage.py migrate` before starting the updated app. Schedule `python manage.py cleanup_orphan_uploads` to remove expired rows.

Choose **Restore draft** to resume editing. Select local files again before saving.

**Page preview** opens the article in a new tab with the current title,
cover and Markdown. Previewing a post doesn't save it or count as a visit.
Comments and reactions are off in the preview.

If another tab has saved the same article, use **Open latest version**.
Your edits are still in the first tab. Copy the changes you want to keep
into the newer version.

### Publishing

Choose **Publish** to publish straight away. For a new article, set a future
date and choose **Schedule**. On an article that's already public,
**Withdraw and schedule** takes the current page offline immediately.
It comes back at the new publication date.

**Move to drafts** saves your edits and takes the article offline or cancels
its schedule. The outdated content reminder just displays a notice on the
page.

You can also publish or withdraw several articles from the list. Use the
publication status filter to find scheduled articles.

Scheduled articles appear automatically. If an extension needs to be notified
when they appear, run `python manage.py dispatch_publications` once a minute.

### History

Choose a date under **History** to load an earlier title, excerpt and
Markdown into the editor. Check the preview before saving. The URL, cover,
categories and tags stay as they are.

When you edit, withdraw or reschedule a published article, **History** keeps
the previous text. It stores up to ten versions. Deleting the article also
deletes its history.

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
