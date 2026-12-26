# Bird2Gmail

Bird2Gmail converts your Thunderbird message filters into a file that Gmail can import. It is written for Linux and Windows.

It only reads Thunderbird's filter files and never changes them. It does not go online, ask for a password, or overwrite existing files.

## Requirements

Python 3.9 or newer. There is nothing else to install.

On Windows, get Python from [python.org](https://www.python.org/downloads/). Most Linux systems already have it.

## 1. Convert your filters

**Windows:** double-click `Bird2Gmail.py`, or open a terminal in its folder and run:

```bash
py Bird2Gmail.py
```

**Linux:** open a terminal in its folder and run:

```bash
python3 Bird2Gmail.py
```

The script lists the Thunderbird accounts that have filters. Type the number of the one you want. It saves `gmail-filters.xml` in the current folder and lists any filters it could not convert.

To convert more than one account, run it again. If `gmail-filters.xml` already exists, the new file is called `gmail-filters-2.xml`, and so on.

## 2. Import them into Gmail

Use a web browser, not the phone app.

1. Open Gmail, click the gear icon, then **See all settings**.
2. Open the **Filters and Blocked Addresses** tab.
3. Click **Import filters** at the bottom, choose the XML file, then click **Open file**.
4. Untick anything you don't want, then click **Create filters**.

Importing the same file twice may create duplicate filters.

## What gets converted

| Thunderbird | Gmail |
| --- | --- |
| Move to folder | Add a label and skip the inbox |
| Copy to folder | Add a label |
| Move to Trash, or delete | Delete |
| Mark as read | Mark as read |
| Add star | Star |
| Tag | Add a label (as an extra filter if there is already a label) |
| Forward | Forward (the address must first be verified in Gmail) |
| Set priority to High or Highest | Always mark as important |
| Set junk status to not junk | Never send to spam |

Conditions on From, To, Cc, Subject, Body, size and attachments are supported, including "match all" and "match any".

These filters are skipped and listed on screen:

- Disabled filters
- Filters that don't run on incoming mail, such as manual-only ones
- Filters that match all messages
- Filters that move mail to Spam, Junk, Drafts or Sent
- Filters with conditions Gmail has no match for, such as message age, tags or most custom headers

If only one of a filter's actions has no Gmail equivalent, the rest is still converted and the script tells you what was left out.

## Differences in Gmail

- **Whole words:** Thunderbird's "contains" matches anywhere in the text. Gmail generally matches whole words, so a filter for "book" may no longer catch "facebook".
- **Exact matches:** "is", "begins with" and "ends with" on the subject or body become "contains".
- **Several labels:** Gmail applies every filter that matches. Thunderbird stops once it has moved a message.

## If your filters aren't found

In Thunderbird, open **Help > Troubleshooting Information** to find your profile folder. The filters are in files called `msgFilterRules.dat`, in the account folders under `ImapMail` or `Mail`. Pass the file to the script:

```bash
python3 Bird2Gmail.py "path/to/msgFilterRules.dat"
```

On Windows, use `py` instead of `python3`.

## Options

| Option | Meaning |
| --- | --- |
| `FILTER_FILE` | Convert this `msgFilterRules.dat` instead of asking |
| `-o FILE` | Choose the output file name |
| `-h` | Show help |
