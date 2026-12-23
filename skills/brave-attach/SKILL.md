---
name: brave-attach
description: Start Brave with remote debugging and attach a Selenium driver on macOS. Use before any browser-automation task (email-digest unsubscribe, invoice-admin Google Ads download), to read a Naver page (Naver Map, a Naver blog, a naver.me link) in opencode, or to debug "cannot connect to Brave / chromedriver" errors.
---

# agentkit Brave attach check

## Steps
1. `python skills/brave-attach/scripts/brave_attach.py`.
2. On success it prints `attached. current_url=...`. If it fails, the printed
   error tells you whether Brave failed to launch or the debugging port was not
   reachable.

## Reading Naver, in opencode

Chaehan, 2026-12-23: "remember once and for all to use brave in a tunnel to use
naver". Naver is read through his Brave from the start, with no try in another
browser first. This route is for opencode. Claude's own tools refuse Naver and
say not to try the site another way, so a Claude session (Claude Code, Claude
Duet) neither runs these steps nor starts opencode for them: it says so in one
sentence and gives Chaehan the question to paste into opencode.

1. Run step 1 above. It restarts Brave when the debugging port is closed, and
   Brave reopens its windows.
2. Attach with `chrome_driver_attach(debugger_address="127.0.0.1:9222")` from
   `agentkit.browser`, call `set_page_load_timeout(30)` (a blog page hung
   without it on 2026-12-21), and open the page in a new tab.
3. Wait 6 s, then read the text of the page and of each iframe: Naver keeps the
   content of a place and of a blog post in iframes.
4. Close the tab you opened.

This read the page of a pool on Naver Map on 2026-12-21, with its address,
phone and notices.
