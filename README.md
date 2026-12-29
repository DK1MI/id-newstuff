# /idgames newstuff RSS

RSS feed of new uploads to the Doom archive [/idgames](https://www.gamers.org/pub/idgames/newstuff/).
Each item has the title from the WAD's readme, the full readme as its body, and a link to its Doomworld page.

**Feed: https://rz01.org/id-newstuff/feed.xml**

The files are read from the [FU Berlin mirror](https://ftp.fu-berlin.de/pc/games/idgames/newstuff/).

A GitHub Action checks for new files every hour and publishes the feed to GitHub Pages.
`cache.json` holds what has already been fetched; the action updates it.

To build the feed yourself (Python 3, no dependencies):

    python3 idgames_rss.py -o feed.xml
