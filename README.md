# RefurbLog

RefurbLog is a small web app for people who buy laptops, phones and tablets to
fix and resell. It will keep track of what each device is, what it still needs,
what it really cost and what it earned. You run it on your own server at home.

## Status

Still a work in progress, but you can use it for real devices. You can set a
password and a home currency, add, edit and delete devices and lots, and group,
sort and search the list. You can also add costs and sell devices, and see your
profit and how much of the money for a lot is back. Parts work too: there is a
shopping list, a stock of spare parts, and a For parts pile for devices that you
take apart. Every device has a test checklist, checkmarks for what to do before
you sell it, and photos. RefurbLog reminds you to charge devices that you put
away, also by email, and makes a backup every night. Import, export and a demo
mode come next.

## Try it

You need Python 3.12 or newer, on Linux or macOS. Clone the repo, open a
terminal in its folder and run:

```
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/flask --app refurblog run
```

Then open http://127.0.0.1:5000. To open it from a phone on the same network,
add `--host 0.0.0.0` to the last command and use your computer's address.
If port 5000 is already in use, add `--port 5001`.

## Email

Charging reminders show in the app. To get them by email too, make a file named
`.env` in the folder of the repo, with the login of your mail account:

```
REFURBLOG_SMTP_HOST=smtp.example.com
REFURBLOG_SMTP_PORT=587
REFURBLOG_SMTP_USER=you@example.com
REFURBLOG_SMTP_PASSWORD='your password'
REFURBLOG_EMAIL_TO=you@example.com
REFURBLOG_EMAIL_FROM=you@example.com
```

Keep the quotes around the password. Some mail providers want an app password
there, not your normal one. You can leave out the port if it is 587, and the
last line if it is the same as the user. Then restart RefurbLog and tap **Send
test email** in Settings.

## Backups

Every night at 03:00, RefurbLog saves a copy of the database and of all photos.
It keeps the last 7 copies of the database. If it was off at that time, it makes
the backup at the next start.

The backups are in `data/backups`, on the same disk as your data. If that disk
dies, both are lost, so pick a folder on another disk or a NAS in Settings:

1. Connect the disk or NAS first. Otherwise the backups go to the wrong disk.
2. Make a folder for the backups on it. RefurbLog does not make one.
3. Type its whole path in Settings, such as `/mnt/nas/refurblog`, and tap **Save
   folder**. Then tap **Back up now**, so the first backup is there right away.

If the folder is not there at night, nothing is saved and the dashboard says so.
Backups are not encrypted and hold everything you noted, so keep them private.

## Restore a backup

`HOW-TO-RESTORE.txt` in the backup folder has the same steps with your own paths.

1. Stop RefurbLog.
2. Rename the `data` folder, for example to `data-old`. Do not delete it.
3. Make a new, empty `data` folder.
4. Copy the newest `refurblog-....db` from the backup folder into it, and name it
   `refurblog.db`. If you never picked a folder, the backups are now in
   `data-old/backups`.
5. Copy the folder `photos` from the backup folder into it.
6. The user that runs RefurbLog must be able to write to the new folder and
   everything in it.
7. Start RefurbLog and log in with the password from the day of the backup.
8. Check your devices and photos. If you had picked a backup folder, open
   Settings, save it again and tap **Use this folder from now on**. Until then,
   RefurbLog makes no new backups in it.

## Good to know

- Everything is saved in the `data` folder, also the photos. RefurbLog makes them
  smaller and removes hidden data such as the location.
- It is meant for a home network or a VPN. Do not open it to the internet.

## License

AGPL-3.0
