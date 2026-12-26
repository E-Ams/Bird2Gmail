#!/usr/bin/env python3
"""Bird2Gmail: convert Thunderbird message filters into a file that Gmail can import.

Works on Linux and Windows. Needs Python 3.9 or newer and nothing else.

HOW TO RUN
  Windows: install Python from https://www.python.org/downloads/ if needed,
           then double-click this file, or in a terminal run:
               py Bird2Gmail.py
  Linux:   in a terminal run:
               python3 Bird2Gmail.py

The script finds your Thunderbird accounts, asks which one to convert, and
saves a new file called gmail-filters.xml in the current folder. It then
tells you how to import that file into Gmail.

IS IT SAFE?
  It only reads Thunderbird's filter file and never changes it. It does not
  go online and does not log in to anything. It never overwrites a file.

OPTIONS
  python3 Bird2Gmail.py FILTER_FILE     convert a specific msgFilterRules.dat
  python3 Bird2Gmail.py -o OUTPUT.xml   choose the output file name
"""

import argparse
import base64
import configparser
import os
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import unquote, urlsplit

ATOM = "http://www.w3.org/2005/Atom"
APPS = "http://schemas.google.com/apps/2006"

# Thunderbird filter type bits that run automatically on incoming mail
# (before and after junk classification).
INCOMING = 1 | 32

MAX_QUERY = 1500  # Gmail is reported to reject longer criteria

DEFAULT_TAGS = {
    "$label1": "Important",
    "$label2": "Work",
    "$label3": "Personal",
    "$label4": "To Do",
    "$label5": "Later",
}

TERM = re.compile(
    r'\s*(?P<bool>AND|OR) (?P<open>[(\[])'
    r'(?P<field>"[^"]*"|[^,]*),(?P<op>[^,]*),'
    r'(?P<value>"(?:[^"\\]|\\.)*"|.*?)(?P<close>[)\]])'
    r'(?=\s+(?:AND|OR) [(\[]|\s*$)'
)


class Unsupported(Exception):
    """The filter has no safe Gmail equivalent."""


# --- Reading Thunderbird's file ---------------------------------------------


def parse_rules(text):
    """Return a list of {name, enabled, type, actions, condition} dicts."""
    rules = []
    for line in text.splitlines():
        match = re.match(r'(\w+)="(.*)"\s*$', line)
        if not match:
            continue
        key = match[1]
        value = re.sub(r'\\(["\\])', r"\1", match[2])
        if key == "name":
            rules.append({"name": value, "enabled": True, "type": INCOMING,
                          "actions": [], "condition": ""})
        elif not rules:
            continue  # file header (version, logging)
        elif key == "enabled":
            rules[-1]["enabled"] = value == "yes"
        elif key == "type":
            rules[-1]["type"] = int(value)
        elif key == "action":
            rules[-1]["actions"].append([value, ""])
        elif key == "actionValue" and rules[-1]["actions"]:
            rules[-1]["actions"][-1][1] = value
        elif key == "condition":
            rules[-1]["condition"] = value
    return rules


def parse_condition(text):
    """Parse a condition into nested ("AND"|"OR", [children]) / term tuples.

    A term opened with "[" starts a group and one closed with "]" ends it, so
    `OR (a) OR [b) AND (c]` means `a OR (b AND c)`.
    """
    if text.strip().startswith("ALL"):
        raise Unsupported("it matches all messages")
    stack = [None]
    joins = []
    pos = 0
    while text[pos:].strip():
        match = TERM.match(text, pos)
        if not match:
            raise Unsupported(f"could not parse condition: {text[pos:].strip()}")
        pos = match.end()
        join = match["bool"]
        if match["open"] == "[":
            joins.append(join)
            stack.append(None)
        value = match["value"]
        if len(value) > 1 and value[0] == value[-1] == '"':
            value = re.sub(r"\\(.)", r"\1", value[1:-1])
        term = ("TERM", match["field"].strip('"').lower(), match["op"], value)
        stack[-1] = combine(stack[-1], join, term)
        if match["close"] == "]":
            if len(stack) == 1:
                raise Unsupported("unbalanced condition groups")
            group = stack.pop()
            stack[-1] = combine(stack[-1], joins.pop(), group)
    if len(stack) != 1 or stack[0] is None:
        raise Unsupported("empty or unbalanced condition")
    return stack[0]


def combine(left, join, right):
    if left is None:
        return right
    if left[0] == join:
        return (join, left[1] + [right])
    return (join, [left, right])


# --- Building the Gmail query -----------------------------------------------


def quote(value):
    value = value.replace('"', " ").strip()
    if not value:
        raise Unsupported("a condition has an empty value")
    if re.fullmatch(r"[\w@.][\w@.-]*", value) and value not in ("OR", "AND"):
        return value
    return f'"{value}"'


def term_query(term, notes):
    _, field, op, value = term
    if field == "size":
        operator = {"greater than": "larger", "less than": "smaller"}.get(op)
        if operator and value.strip().isdigit():
            return f"{operator}:{value.strip()}K"
        raise Unsupported(f"unsupported condition: size {op}")
    if field == "has attachment status":
        negative = op == "isn't"
        return ("-" if negative else "") + "has:attachment"

    if op not in ("contains", "is", "doesn't contain", "isn't",
                  "begins with", "ends with"):
        raise Unsupported(f"unsupported condition: {field} {op}")
    prefixes = {
        "from": ["from:"],
        "to": ["to:"],
        "cc": ["cc:"],
        "to or cc": ["to:", "cc:"],
        "all addresses": ["from:", "to:", "cc:"],
        "subject": ["subject:"],
        "body": [""],
        "list-id": ["list:"],
    }.get(field)
    if prefixes is None:
        raise Unsupported(f"unsupported condition field: {field}")

    if op in ("begins with", "ends with") or (
            op in ("is", "isn't") and field in ("subject", "body")):
        notes.append(f'"{field} {op} {value}" became a plain "contains" match')
    parts = [f"{p}({quote(value)})" if p else quote(value) for p in prefixes]
    query = parts[0] if len(parts) == 1 else f"({' OR '.join(parts)})"
    return f"-{query}" if op in ("doesn't contain", "isn't") else query


def query_for(node, notes):
    if node[0] == "TERM":
        return term_query(node, notes)
    joiner = " OR " if node[0] == "OR" else " "
    parts = [query_for(child, notes) if child[0] == "TERM"
             else f"({query_for(child, notes)})" for child in node[1]]
    return joiner.join(parts)


def criteria_for(node, notes):
    """Use Gmail's own From/To/Subject boxes when possible, else a query."""
    terms = [node] if node[0] == "TERM" else node[1]
    fields = {t[1] if t[0] == "TERM" else None for t in terms}
    query = query_for(node, notes)
    if len(query) > MAX_QUERY:
        notes.append(f"criteria are {len(query)} characters; Gmail may reject them")
    if (len(fields) == 1 and fields <= {"from", "to", "subject"}
            and all(t[2] not in ("doesn't contain", "isn't") for t in terms)):
        joiner = " OR " if node[0] == "OR" else " "
        return {fields.pop(): joiner.join(quote(t[3]) for t in terms)}
    return {"hasTheWord": query}


# --- Actions ----------------------------------------------------------------


def decode_utf7(name):
    """Decode IMAP modified UTF-7 folder names (e.g. "Entw&APw-rfe")."""
    def repl(match):
        if not match[1]:
            return "&"
        data = match[1].replace(",", "/")
        return base64.b64decode(data + "=" * (-len(data) % 4)).decode("utf-16-be")
    try:
        return re.sub(r"&([A-Za-z0-9+,]*)-", repl, name)
    except ValueError:
        return name


def folder_props(uri, archive, notes):
    """Return Gmail properties for a move (archive=True) or copy to a folder."""
    parts = urlsplit(uri)
    path = unquote(uri.split(parts.netloc, 1)[1] if parts.netloc else uri).strip("/")
    if parts.scheme == "imap":
        path = decode_utf7(path)
    props = {"shouldArchive": "true"} if archive else {}
    if path.upper() == "INBOX":
        return {}
    if path.upper().startswith("INBOX/"):  # common on non-Gmail servers
        path = path[6:]
    if path.lower() in ("trash", "deleted", "deleted items", "deleted messages"):
        return {"shouldTrash": "true"}
    if path.lower() in ("spam", "junk", "junk e-mail", "drafts", "sent"):
        raise Unsupported(f'Gmail filters cannot move mail to "{path}"')
    special = re.match(r"\[(?:Gmail|Google Mail)\]/(.+)", path)
    if special:
        name = special[1]
        system = {
            "All Mail": {},
            "Starred": {"shouldStar": "true"},
            "Important": {"shouldAlwaysMarkAsImportant": "true"},
        }
        if name in ("Trash", "Bin"):
            return {"shouldTrash": "true"}
        if name in ("Spam", "Drafts", "Sent Mail"):
            raise Unsupported(f'Gmail filters cannot move mail to "{name}"')
        if name in system:
            return {**props, **system[name]}
        notes.append(f'"{path}" is under Gmail\'s reserved [Gmail] folder; '
                     f'using label "{name}"')
        path = name
    return {**props, "label": path}


def actions_for(actions, notes):
    """Return (properties, extra labels). Gmail allows one label per filter."""
    props, labels = {}, []
    for action, value in actions:
        if action in ("Move to folder", "Copy to folder"):
            new = folder_props(value, action.startswith("Move"), notes)
            if "label" in new:
                labels.append(new.pop("label"))
            props.update(new)
        elif action == "AddTag":
            label = DEFAULT_TAGS.get(value, value)
            labels.append(label)
            notes.append(f'tag "{label}" became an extra Gmail label')
        elif action == "Mark read":
            props["shouldMarkAsRead"] = "true"
        elif action == "Mark flagged":
            props["shouldStar"] = "true"
        elif action == "Delete":
            props["shouldTrash"] = "true"
        elif action == "Forward":
            props["forwardTo"] = value
            notes.append(f"{value} must be a verified forwarding address in Gmail")
        elif action == "Change priority" and value in ("High", "Highest"):
            props["shouldAlwaysMarkAsImportant"] = "true"
        elif action == "JunkScore" and value == "0":
            props["shouldNeverSpam"] = "true"
        else:
            notes.append(f'action "{action}" has no Gmail equivalent; left out')
    if not props and not labels:
        raise Unsupported("none of its actions can be converted")
    return props, labels


# --- Conversion and output --------------------------------------------------


def convert(rule):
    """Return (list of Gmail property dicts, notes) for one Thunderbird rule."""
    if not rule["enabled"]:
        raise Unsupported("it is disabled in Thunderbird")
    if not rule["type"] & INCOMING:
        raise Unsupported("it does not run on incoming mail in Thunderbird")
    notes = []
    criteria = criteria_for(parse_condition(rule["condition"]), notes)
    props, labels = actions_for(rule["actions"], notes)
    first = {**criteria, **props}
    if labels:
        first["label"] = labels[0]
    return [first] + [{**criteria, "label": x} for x in labels[1:]], notes


def build_xml(entries):
    ET.register_namespace("", ATOM)
    ET.register_namespace("apps", APPS)
    feed = ET.Element(f"{{{ATOM}}}feed")
    ET.SubElement(feed, f"{{{ATOM}}}title").text = "Mail Filters"
    for number, props in enumerate(entries, 1):
        entry = ET.SubElement(feed, f"{{{ATOM}}}entry")
        ET.SubElement(entry, f"{{{ATOM}}}category", term="filter")
        ET.SubElement(entry, f"{{{ATOM}}}title").text = "Mail Filter"
        ET.SubElement(entry, f"{{{ATOM}}}id").text = (
            f"tag:mail.google.com,2008:filter:{number}")
        ET.SubElement(entry, f"{{{ATOM}}}content")
        for name, value in props.items():
            ET.SubElement(entry, f"{{{APPS}}}property", name=name, value=value)
    ET.indent(feed)
    return ET.tostring(feed, encoding="utf-8", xml_declaration=True)


# --- Finding Thunderbird accounts -------------------------------------------


def thunderbird_dirs():
    """Return the places Thunderbird keeps its data on this system."""
    home = Path.home()
    if sys.platform == "win32":
        roaming = Path(os.environ.get("APPDATA") or home / "AppData/Roaming")
        local = Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local")
        store = (local / "Packages").glob(
            "MozillaThunderbird*/LocalCache/Roaming/Thunderbird")
        return [roaming / "Thunderbird", *store]
    return [
        home / ".thunderbird",
        home / ".config/thunderbird",
        home / "snap/thunderbird/common/.thunderbird",
        home / ".var/app/org.mozilla.Thunderbird/.thunderbird",
        home / ".var/app/org.mozilla.thunderbird/.thunderbird",
    ]


def profile_dirs(base):
    """Return the profiles listed in profiles.ini, plus any in the usual spots."""
    found = [*base.glob("*/"), *base.glob("Profiles/*/")]
    ini = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        ini.read(base / "profiles.ini", encoding="utf-8-sig")
    except (configparser.Error, UnicodeDecodeError):
        return found
    for section in ini.sections():
        path = ini[section].get("Path")
        if section.startswith("Profile") and path:
            found.append(base / path)  # an absolute path replaces base
    return found


def find_accounts():
    """Return (filter file, rules) for every account that has filters."""
    accounts = {}
    for base in thunderbird_dirs():
        for profile in profile_dirs(base):
            for kind in ("ImapMail", "Mail"):
                for path in sorted(profile.glob(f"{kind}/*/msgFilterRules.dat")):
                    path = path.resolve()
                    if path not in accounts:
                        rules = read_rules(path)
                        if rules:
                            accounts[path] = rules
    return list(accounts.items())


def read_rules(path):
    data = Path(path).read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("latin-1")
    return parse_rules(text)


def choose_account():
    """Ask which account to convert. Return its rules."""
    accounts = find_accounts()
    if not accounts:
        print("No Thunderbird filters were found in the usual places.\n"
              "In Thunderbird, open Help > Troubleshooting Information to find "
              "your\nprofile folder. The filters are in a file called "
              "msgFilterRules.dat,\nunder ImapMail or Mail.\n")
        answer = input("Full path to msgFilterRules.dat (Enter to quit): ")
        answer = answer.strip().strip("\"'")
        if not answer:
            sys.exit("Nothing was converted.")
        return read_rules(Path(answer).expanduser())

    print("Thunderbird accounts with filters:\n")
    for number, (path, rules) in enumerate(accounts, 1):
        print(f"  {number}. {path.parent.name} - {len(rules)} filter(s)")
        print(f"     {path}")
    while True:
        answer = input(f"\nWhich one do you want to convert? "
                       f"(1-{len(accounts)}, Enter to quit): ").strip()
        if not answer:
            sys.exit("Nothing was converted.")
        if answer.isdecimal() and 1 <= int(answer) <= len(accounts):
            return accounts[int(answer) - 1][1]
        print("Please type one of the numbers shown.")


# --- Program ----------------------------------------------------------------

NEXT_STEPS = """
HOW TO IMPORT INTO GMAIL (use a web browser, not the phone app)
  1. Open Gmail, click the gear icon, then "See all settings".
  2. Open the "Filters and Blocked Addresses" tab.
  3. Click "Import filters" at the bottom, choose the file above,
     then click "Open file".
  4. Untick anything you don't want, then click "Create filters".

GOOD TO KNOW
  - "Move to folder" becomes "add a label and skip the inbox".
  - Gmail generally matches whole words. A Thunderbird filter for "book"
    also matches "facebook"; in Gmail it may not.
  - Gmail applies every filter that matches, so one message can get several
    labels. Thunderbird stops after it moves a message.
  - Importing the same file twice may create duplicate filters.
"""


def write_new(path, data):
    """Write to path, or to a numbered name if it exists. Return the path."""
    path = Path(path)
    candidate, number = path, 2
    while True:
        try:
            with open(candidate, "xb") as file:
                file.write(data)
            return candidate.resolve()
        except FileExistsError:
            candidate = path.with_name(f"{path.stem}-{number}{path.suffix}")
            number += 1


def run():
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", nargs="?", metavar="FILTER_FILE",
                        help="a msgFilterRules.dat file (default: ask)")
    parser.add_argument("-o", "--output", default="gmail-filters.xml",
                        help="output file (default: gmail-filters.xml)")
    args = parser.parse_args()

    print("Bird2Gmail - Thunderbird to Gmail filter converter")
    print("Your Thunderbird filters are only read, never changed.\n")
    rules = read_rules(args.input) if args.input else choose_account()
    if not rules:
        sys.exit("That file contains no Thunderbird filters.")

    entries, converted, skipped, noted = [], 0, [], []
    for rule in rules:
        try:
            new, notes = convert(rule)
        except Unsupported as error:
            skipped.append(f"  - {rule['name']}: {error}")
            continue
        entries += new
        converted += 1
        noted += [f"  - {rule['name']}: {note}" for note in notes]

    if skipped:
        print("\nNOT CONVERTED (add these in Gmail by hand if you need them)")
        print("\n".join(skipped))
    if noted:
        print("\nCONVERTED, BUT PLEASE CHECK")
        print("\n".join(noted))
    if not entries:
        sys.exit("\nNo filters could be converted, so no file was saved.")
    output = write_new(args.output, build_xml(entries))
    print(f"\nConverted {converted} of {len(rules)} Thunderbird filters "
          f"into {len(entries)} Gmail filters.\nSaved to: {output}")
    print(NEXT_STEPS)


def main():
    if sys.version_info < (3, 9):
        sys.exit("This script needs Python 3.9 or newer.")
    for stream in (sys.stdout, sys.stderr):
        if stream is not None:
            stream.reconfigure(errors="replace")  # older Windows consoles
    try:
        run()
    except OSError as error:
        sys.exit(f"Could not read or write a file: {error}")
    except (KeyboardInterrupt, EOFError):
        sys.exit("\nStopped.")


if __name__ == "__main__":
    # When double-clicked on Windows, keep the window open to show the result.
    if sys.platform == "win32" and len(sys.argv) == 1 and sys.stdin.isatty():
        try:
            main()
        except SystemExit as stop:
            if stop.code:
                print(stop.code)
        input("Press Enter to close.")
    else:
        main()
