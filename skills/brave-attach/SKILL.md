---
name: brave-attach
description: Open web pages in Chaehan's own Brave, from Claude and from opencode, and attach a Selenium driver to it on macOS. Use whenever a task opens a browser, in place of the browser built into the Claude app, and before any browser-automation task (email-digest unsubscribe, invoice-admin Google Ads download), to read a Naver page (Naver Map, a Naver blog, a naver.me link) in opencode, or to debug "cannot connect to Brave / chromedriver" errors.
---

# agentkit Brave

Chaehan, 2026-12-23: "the brave skill implemented for opencode should be used by
claude whenever opening a browser". Every page opens in Chaehan's Brave, with
the sign-ins it holds. Two exceptions: work as chaehan.so@virtualfriend.chat
runs in Safari (RULES.md 263), and a local page or dev server of a project may
use the browser pane of the Claude app.

## In Claude

1. Open the page with the Claude in Chrome tools (`mcp__claude-in-chrome__*`),
   whose extension runs in Brave: `navigate` with `newTab: true`, then read,
   click and type with the same tools.
2. Use the attach script below for what those tools cannot do (a loop over many
   pages, a download), on a site that step 1 has opened. The attach has no site
   check of its own, so step 1 comes first for every new site.
3. When step 1 refuses a site, as it does Naver, stop there: no attach, no
   other browser and no opencode started for it. Say it in one sentence and
   give Chaehan the question to paste into opencode.
4. Close the tabs you opened, before the reply. When `tabs_close_mcp` refuses
   one (it left the session's tab group), close it through the debugging port:
   `curl -s http://127.0.0.1:9222/json` lists each tab's id and address, and
   `curl -s -X PUT http://127.0.0.1:9222/json/close/<id>` closes it. Close only
   a tab you opened, then list the tabs again to see that it is gone.

## Attach script, in opencode and in Claude
1. `python skills/brave-attach/scripts/brave_attach.py`.
2. On success it prints `attached. current_url=...`. If it fails, the printed
   error tells you whether Brave failed to launch or the debugging port was not
   reachable.

## Reading Naver, in opencode

Chaehan, 2026-12-23: "remember once and for all to use brave in a tunnel to use
naver". Naver is read through Chaehan's Brave from the start, with no try in another
browser first. This route is for opencode. Claude's own tools refuse Naver and
say not to try the site another way, so a Claude session (Claude Code, Claude
Duet) neither runs these steps nor starts opencode for them: it says so in one
sentence and gives Chaehan the question to paste into opencode.

1. Run the attach script above. It restarts Brave when the debugging port is closed, and
   Brave reopens its windows.
2. Attach with `chrome_driver_attach(debugger_address="127.0.0.1:9222")` from
   `agentkit.browser`, call `set_page_load_timeout(30)` (a blog page hung
   without it on 2026-12-21), and open the page in a new tab.
3. Wait 6 s, then read the text of the page and of each iframe: Naver keeps the
   content of a place and of a blog post in iframes.
4. Close the tab you opened.

This read the page of a pool on Naver Map on 2026-12-21, with its address,
phone and notices.
