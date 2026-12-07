# Agenda mode: one-time setup

Bibi reads and adds events in your **Google Calendar**. Samsung Calendar syncs
with Google, so new events show up on your phone by themselves.

> Check once on your phone: Samsung Calendar > Menu > Settings > "Add new events to"
> (or the calendar selector when you make an event) = your **Google** account,
> not "Samsung account" / "My calendar on device". Only Google events are visible to Bibi.

## 1. Google Cloud (about 5 minutes, free, once)
Names in Google's website change now and then, but the steps stay the same.

1. Go to https://console.cloud.google.com and create a project (name: `Bibi`).
2. **APIs & Services > Library** > search **Google Calendar API** > **Enable**.
3. **OAuth consent screen** (now called *Google Auth Platform*):
   user type **External**, app name `Bibi`, your own e-mail address.
   Add yourself as a **test user** (and anyone else who will use agenda mode).
4. **Credentials > Create credentials > OAuth client ID**,
   type **Desktop app** > **Download JSON**.
5. Save that file as:

   `C:\Tools\Private_Info_BiBi\agenda\client_secret.json`

   (create the `agenda` folder if it isn't there)

### Important: the 7-day login
While the consent screen is in **Testing**, Google ends the login after **7 days**
and you have to `/connect` again. To avoid that, open the consent screen and click
**Publish app** (status: *In production*). For personal use you can leave it
unverified: at login Google shows "Google hasn't verified this app", click
**Advanced > Go to Bibi (unsafe)**. It is your own app that only you log in to.

## 2. Use it
* `ai agenda`  starts Bibi and goes straight into agenda mode.
* Inside a normal chat (also on the phone web page): type `/agenda`.
* On the phone web page there is an **Agenda** tab (it shows up once `client_secret.json` is in place).
  Inside `/work` you can also type `/agenda`.
* First login at the PC: Bibi opens a browser there. First login on the phone: Bibi shows a Google link,
  you approve, the page then says it can't be reached (expected), and you paste the address of that
  page (starts with `http://127.0.0.1`) back into Bibi.

In agenda mode:

| You type | What happens |
|---|---|
| `/today` `/week` `/month` | list + short summary of what you have to do (week = until Sunday, month = until the end of the month) |
| `/add dentist friday 14:00` | Bibi shows the event, you type `y`, it is saved to Google (and your phone) |
| `/delete dentist friday` | Bibi shows the matching event, you type `y`, it is deleted (also on your phone) |
| any question | e.g. "what do I have on Thursday?", "am I free tomorrow afternoon?" |
| `/connect` `/disconnect` | log in again / remove the login |
| `/back` | back to the normal chat |

## Safety
* Bibi can **read**, **add** and **delete** events. She can't edit them (to move one she deletes
  it and adds the new one, and you confirm both).
* Every new event and every deletion needs your `y` first. The program asks, not the model.
* She deletes **one event at a time** (at most 3 after one request). If several events match
  she asks which one. For a repeating event only that one occurrence is deleted, never the
  whole series. Read-only calendars (holidays, other people's) can't be touched.
* Deleted events usually stay in Google Calendar's **Bin** for a while (calendar.google.com >
  Bin), so you can restore a mistake. Guests of a deleted event are not notified.
* The login is saved per person as a token in `DATA\agenda\<name>.token.json`
  (no password). `DATA` is off limits for work mode, so no agent can read it.
* Remove access any time: `/disconnect`, or at https://myaccount.google.com/permissions
