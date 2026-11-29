---
name: brave-attach
description: Start Brave with remote debugging and attach a Selenium driver on macOS, then work inside a signed-in page (a site builder, a dashboard, a console) to change a setting and test it. Use before any browser-automation task (email-digest unsubscribe, invoice-admin Google Ads download, a Dorik or Search Console setting) or to debug "cannot connect to Brave / chromedriver" errors.
---

# agentkit Brave attach check

## Steps
1. `python skills/brave-attach/scripts/brave_attach.py`.
2. On success it prints `attached. current_url=...`. If it fails, the printed
   error tells you whether Brave failed to launch or the debugging port was not
   reachable.

## Working in a page

1. Pick the tab by its URL. List `d.window_handles`, switch to each, and keep
   the one whose `d.current_url` has the host you need (`app.dorik.com`). A
   tab Chaehan names is that tab; never pick one by its position (RULES.md 88).
2. Find the screen by its label. When the service's help names a path
   ("Settings → Custom Domain"), search the page's text for each label in
   turn, `d.find_elements("xpath", "//*[contains(normalize-space(.), 'Custom Domain')]")`,
   click the innermost match, and read `document.body.innerText` again. Try the
   site's settings, its gear and its menu entries before you conclude the label
   is missing. Asking Chaehan where a label is comes last, after that search,
   and names what you searched (RULES.md 95 and 233).
3. Make the change Chaehan asked for on that screen, save it, and read the
   setting back from the page.
4. Test from outside: the URL the fault was on (`curl -sI`) answers as it
   should, or the console shows the new state.
5. Report in plain words: what was wrong, where you fixed it and why there,
   and what the test showed. A sign-in, a code or a payment is the only step
   that goes back to Chaehan.
