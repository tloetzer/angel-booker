# angel-booker

Verwaltet mehrere Engelsystem-Schichten in einer dauerhaft laufenden TUI und meldet das eigene Konto dafür an.
Python 3.9 oder neuer, keine zusätzlichen Pakete.

```sh
./angel-booker
```

Mit `a` eine Schicht per ID oder vollständiger Schicht-URL hinzufügen; optional
hinter einem Leerzeichen die Engeltyp-ID angeben (z. B. `4711 7`). URLs müssen
zur gleichen Instanz gehören. Mit den Pfeiltasten eine Schicht auswählen.
Standardmäßig ist die Tabelle nach Schichtzeit aufsteigend sortiert; fehlende Werte
stehen am Ende. Mit `<` und `>` die Sortierspalte wechseln. Ein `↑` markiert die
aktive Spalte. Die Auswahl bleibt dabei auf derselben Schicht.
Die Tabelle zeigt Name, Start- und Endzeit der Schicht (in der Instanz-Zeitzone),
Status und nächsten Versuch. Name und Zeiten werden von der Schichtseite geladen
und lokal gespeichert; bis zum Laden steht dort `-`. Auch nach erfolgreichen Buchungen läuft die TUI weiter.

Mit `d` wird die ausgewählte Schicht **nur aus der lokalen Liste entfernt**.
Weitere Versuche werden gestoppt. **Bestehende Buchungen werden niemals storniert.**
Eine bereits gesendete Anmeldung kann noch erfolgreich abgeschlossen werden.
Mit `r` einen Fehler erneut versuchen; mit `q` die TUI beenden.

Die Liste samt Status und nächsten Prüfzeitpunkten wird automatisch atomar in
`shifts.json` gespeichert und beim nächsten Start wieder geladen. Die Datei enthält
keine Passwörter oder Sitzungscookies. Mit `--state-file /pfad/schichten.json`
einen anderen Speicherort wählen, etwa für eine zweite Instanz. Eine Statusdatei
gehört jeweils zu genau einer Instanz. Bestätigte Buchungen werden beim Neustart
als solche angezeigt; noch offene Anmeldungen werden vor einem Versuch erneut
auf der Website geprüft. Fehler bleiben sichtbar und können mit `r` erneut versucht werden.

Optional direkt mit einer zusätzlichen Schicht starten:

```sh
./angel-booker --shift 4711
```

Für das bisherige Verhalten ohne TUI (eine Schicht buchen, dann beenden):

```sh
./angel-booker --once --shift 4711
```

`--once` verwendet die lokale TUI-Schichtliste nicht.

Alternativ die Schicht-URL übergeben (wegen `&` in Anführungszeichen):

```sh
./angel-booker --shift-url 'https://engel.events.ccc.de/shifts?action=view&shift_id=6443'
```

`--shift` und `--shift-url` sind Alternativen. Bei `--shift-url` werden Instanz
und Schicht-ID aus der URL übernommen; deren Instanz hat Vorrang vor `--url`
und `ANGEL_URL`.

Standard-Instanz ist `https://engel.events.ccc.de/`. Mit `--url` oder `ANGEL_URL`
kann eine andere Instanz gewählt werden.

Beim Start prüft das Tool die Sitzung über „Meine Schichten“. Auch vorhandene
Cookies können zu einer anonymen oder abgelaufenen Sitzung gehören; dann wird
die Anmeldung erneut abgefragt. Nach dem Login wird der Zugriff nochmals geprüft.
Eine zuvor abgebrochene Anmeldung verhindert daher keine erneute Passwortabfrage.

Ohne gültige Sitzung fragt das Tool den Engelnamen interaktiv mit
`Engelname:` und danach das Passwort verdeckt mit `Passwort:` ab.
Es müssen keine Umgebungsvariablen gesetzt werden. Optional lässt sich der
Engelname über `--user` oder `ANGEL_USER` und das Passwort über `ANGEL_PASSWORD`
für unbeaufsichtigte Aufrufe bereitstellen. Die Sitzung wird in `cookies` mit Dateirechten `0600` gespeichert und beim nächsten
Aufruf wiederverwendet. Das Passwort wird nicht gespeichert. `cookies` ist in `.gitignore` eingetragen.
Bei SSO stattdessen eine Netscape-Cookie-Datei einer bereits angemeldeten Sitzung
verwenden: `./angel-booker --shift 4711 --cookies /pfad/cookies.txt`.
Mit `--cookies` lässt sich ein anderer Dateipfad zum Laden und Speichern angeben.
Die Datei enthält Zugangsdaten: privat halten und nicht committen.

## Logdatei

Das Tool schreibt mit Zeitstempel und Zeitzone in `angel-booker.log`.
Mit `--log-file /pfad/booker.log` lässt sich der Pfad ändern.
Die Logrotation verwendet `RotatingFileHandler` mit einer Sicherungsdatei
(`angel-booker.log.1`) und 2,5 MiB pro Datei, insgesamt also etwa 5 MiB.
Bei der nächsten Rotation wird die ältere Sicherung gelöscht. Einzelne übergroße
Logeinträge können das Größenlimit überschreiten.
Neue Logdateien verwenden die Standard-Dateirechte des Systems.

Protokolliert werden hinzugefügte und wiederhergestellte Schichten, jeder
Buchungsversuch mit Schicht- und Engeltyp-ID, Formularübermittlung,
Buchungsbestätigung, Fehler sowie Status und Zeitpunkt des nächsten Versuchs.
Auch lokale Entfernung und manuell angestoßene Wiederholungen sind sichtbar.
Passwörter, Cookies, API-Schlüssel, Formularinhalte und HTML-Antworten werden
nicht protokolliert.

## Warteverhalten

- Zeigt die Schichtseite einen Freischaltzeitpunkt, wartet das Tool bis dahin,
  ohne weitere HTTP-Anfragen zu senden. Deutsche und englische Hinweise werden
  erkannt. Die lokale Wartefunktion prüft alle maximal 30 Sekunden die Uhr.
- Optional `ANGEL_API_KEY` setzen: Im aktuellen Upstream liefert
  `/api/v0-beta/shifttypes` das effektive Anmeldefenster in
  `shift.signup_advance` (Sekunden). Zusammen mit `starts_at` aus
  `/shifttypes/{id}/shifts` ergibt sich der Freischaltzeitpunkt:
  `starts_at - signup_advance`. Auch die globale Einstellung ist darin enthalten.
- Ältere API-Versionen liefern das Feld möglicherweise nicht. Fehlender
  API-Zugang oder fehlendes Feld führen zur Verwendung der Schichtseite.
  Ein dort angezeigter Zeitpunkt hat Vorrang.
- Schlägt die Buchung unmittelbar nach dem Warten auf die Freischaltung fehl,
  versucht das Tool es nach 5 Sekunden noch einmal. Danach prüft es bei belegter
  oder anderweitig nicht buchbarer Schicht alle 60 Sekunden erneut. Ein Rennen um den letzten Platz
  wird ebenfalls durch erneute Prüfung behandelt.
- Die Website liefert den Zeitpunkt nur minutengenau. Unbekannte Sprachen oder
  Datumsformate führen zu Prüfungen alle 60 Sekunden.
- Für die Web-Zeit gilt standardmäßig `Europe/Berlin`; andere Event-Zeitzonen
  mit `--timezone` einstellen. API-Zeitangaben enthalten ihre Zeitzone.
- Das Tool verwendet ausschließlich angebotene Anmeldelinks und das reguläre
  POST-Formular mit dessen CSRF-Feldern. Serverregeln gelten weiterhin.
- Die Bestätigung erfolgt über einen Link zur Zielschicht auf „Meine Schichten“.
  Ein erfolgreicher HTTP-Status allein gilt nicht als Buchungsbestätigung.
- Bei mehreren verfügbaren Engeltypen mit `--angel-type 7` auswählen.
  Privilegierte Formulare zum Eintragen anderer Personen werden abgelehnt.
- Strg+C beendet mit Status 130; `q` beendet die TUI mit 0. Im Modus `--once` beenden Fehler mit 1 und bestätigte Anmeldung mit 0.

Eine abgelaufene Sitzung wird in der TUI als Fehler angezeigt; im Modus `--once` beendet sie den Lauf. Netzwerkfehler im Polling werden nach
60 Sekunden erneut geprüft (direkt nach der erwarteten Freischaltung einmal nach
5 Sekunden); bei HTTP 429 wird ein numerisches `Retry-After`
berücksichtigt. Vor einem erneuten Buchungsversuch wird geprüft, ob der vorherige
bereits erfolgreich war. Anmeldung und API-Abfrage haben jeweils 30 Sekunden
HTTP-Timeout. HTTPS ist erforderlich.

## API und Quellen

Die dokumentierte Beta-API ist derzeit auf API-/Bureaucrat-Gruppen beschränkt
und bietet keine Schreiboperation zur Schichtanmeldung. Die Anmeldung verwendet
deshalb die Weboberfläche; der API-Key ist optional.

- [API-Dokumentation](https://engelsystem.de/doc/api/index.html)
- [Aktuelle OpenAPI-Spezifikation](https://github.com/engelsystem/engelsystem/blob/main/resources/api/openapi.yml)
- [Effektives API-Anmeldefenster](https://github.com/engelsystem/engelsystem/blob/main/src/Controllers/Api/Resources/ShiftTypeResource.php)
- [Freischalthinweis der Website](https://github.com/engelsystem/engelsystem/blob/main/includes/view/Shifts_view.php)
- [Web-Anmeldung](https://github.com/engelsystem/engelsystem/blob/main/includes/controller/shift_entries_controller.php)

## Prüfen

```sh
python3 -m unittest -v
./angel-booker --help
```

Die Tests verwenden simulierte Antworten und prüfen Zeitberechnung, Web-Hinweise,
Warten, belegte Schichten, Formularübermittlung inklusive CSRF, Buchungsbestätigung
und die Blockierung von Weiterleitungen auf andere Domains. Ein Live-Test gegen
eine konkrete Instanz wurde noch nicht durchgeführt. Abweichende Instanzversionen
oder Änderungen am HTML können Anpassungen erfordern.
