# Wiki source

These files are the source of the GitHub wiki
(https://github.com/meroclemente12/sms/wiki). File names are wiki page names
(`Data-Model.md` is the page "Data Model"); `_Sidebar.md` is the wiki sidebar.

To publish after editing:

```bash
git clone https://github.com/meroclemente12/sms.wiki.git /tmp/sms-wiki
rsync -a --delete --exclude .git --exclude README.md docs/wiki/ /tmp/sms-wiki/
cd /tmp/sms-wiki && git add -A && git commit -m "Update wiki" && git push
```
