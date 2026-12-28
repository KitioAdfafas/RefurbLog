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
you sell it, and photos. Charging reminders and nightly backups come next.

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

## Good to know

- Everything is saved in the `data` folder, also the photos. RefurbLog makes them
  smaller and removes hidden data such as the location.
- It is meant for a home network or a VPN. Do not open it to the internet.

## License

AGPL-3.0
