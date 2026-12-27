# angel-booker

Wartet auf eine Engelsystem-Schicht und meldet das eigene Konto dafür an.
Python 3.9 oder neuer, keine zusätzlichen Pakete.

```sh
./angel-booker --shift 4711
```

Alternativ die Schicht-URL übergeben (wegen `&` in Anführungszeichen):

```sh
./angel-booker --shift-url 'https://engel.events.ccc.de/shifts?action=view&shift_id=6443'
```

`--shift` und `--shift-url` sind Alternativen. Bei `--shift-url` werden Instanz
und Schicht-ID aus der URL übernommen; deren Instanz hat Vorrang vor `--url`
und `ANGEL_URL`.

Standard-Instanz ist `https://engel.events.ccc.de/`. Mit `--url` oder `ANGEL_URL`
kann eine andere Instanz gewählt werden.

Ohne gespeicherte Sitzung fragt das Tool den Engelnamen interaktiv mit
`Engelname:` und danach das Passwort verdeckt mit `Passwort:` ab.
Es müssen keine Umgebungsvariablen gesetzt werden. Optional lässt sich der
Engelname über `--user` oder `ANGEL_USER` und das Passwort über `ANGEL_PASSWORD`
für unbeaufsichtigte Aufrufe bereitstellen. Die Sitzung wird in `cookies` mit Dateirechten `0600` gespeichert und beim nächsten
Aufruf wiederverwendet. Das Passwort wird nicht gespeichert. `cookies` ist in `.gitignore` eingetragen.
Bei SSO stattdessen eine Netscape-Cookie-Datei einer bereits angemeldeten Sitzung
verwenden: `./angel-booker --shift 4711 --cookies /pfad/cookies.txt`.
Mit `--cookies` lässt sich ein anderer Dateipfad zum Laden und Speichern angeben.
Die Datei enthält Zugangsdaten: privat halten und nicht committen.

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
- Nach Freischaltung prüft das Tool bei belegter oder anderweitig nicht
  buchbarer Schicht alle 60 Sekunden erneut. Ein Rennen um den letzten Platz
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
- Strg+C beendet mit Status 130; Fehler mit 1; bestätigte Anmeldung mit 0.

Eine abgelaufene Sitzung beendet den Lauf. Netzwerkfehler im Polling werden nach
60 Sekunden erneut geprüft; bei HTTP 429 wird ein numerisches `Retry-After`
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
