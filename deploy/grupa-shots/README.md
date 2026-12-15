Screenshots for /grupa/pomoc, the volunteers' guide (app/static/grupa/{sr,en,ru}-{list,status,seekers,showed,pairs,yes,people,person,history,dup}.jpg).

Made-up data only. Dog photos: "Shiba Inu Mutt 1, 3, 4" by Waved, Wikimedia Commons, CC0 (as in deploy/about-shots), and
two drawings from app/static/guide (dog-side.png, dog-head.png). To redo: put mutt1c.jpg, mutt3.jpg, mutt4.jpg and
those two PNGs into one folder, start a local server with an empty DATA_DIR on port 8770
(.venv/bin/python tests/serve_local.py 8770 <empty folder>), then from the project folder
.venv/bin/python deploy/grupa-shots/shots.py <photo folder> (Playwright with the installed Chrome). The screenshots
never show the page heading with the group's name: the guide is open without a password.
