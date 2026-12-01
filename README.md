# mysite

A template for a personal website, styled like [mikewk.com](https://mikewk.com). GitHub hosts it for free. Setup takes about 20 minutes in a browser.

## Setup

Go to [github.com/mkearney/mysite](https://github.com/mkearney/mysite), click "Use this template," and choose "Create a new repository." Name it `yourusername.github.io`, using your GitHub username, and the site will live at that address. Any other name works, but the site ends up at `yourusername.github.io/reponame` instead.

Wait a minute while GitHub builds the site into a branch called `gh-pages`. Then go to Settings, then Pages. Under Source, pick "Deploy from a branch," choose `gh-pages`, and click Save.

Open `site.toml`, click the pencil icon, and replace every `{placeholder}` (braces included) with your own text. Click "Commit changes" to save. Each commit rebuilds the site in about a minute, and then it's live.

## Filling it in

For your photo, open `static/img`, click "Add file," then "Upload files." Then set `avatar` in `site.toml` to the file's name, like `avatar = "img/me.jpg"`.

Your About page is `pages/about.md`. Projects are the `[[projects]]` blocks in `site.toml`. Copy a block to add a project, or delete one to remove it.

Posts go in `posts/`. Click "Add file," then "Create new file," and name it like `2027-01-15-first-post.md`. Start it with these lines:

```
---
title: "Your title"
date: 2027-01-15
---
```

Delete the placeholder posts from the "..." menu on each one.

## Extras

For your own domain, add a file named `CNAME` to `static/` with the domain in it, then follow GitHub's [custom domain guide](https://docs.github.com/en/pages/configuring-a-custom-domain-for-your-github-pages-site). Colors and fonts are at the top of `static/css/main.css`. To preview on your computer, run `python3 build.py --serve` (needs Python 3.12 or newer) and open `http://localhost:8000`.
