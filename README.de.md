# KI-Verkaufsassistent (Smartphones)

[English](README.md) | [Русский](README.ru.md) | [Deutsch](README.de.md)

Ein lokaler Assistent für einen Smartphone-Katalog mit einer Chat-Oberfläche in
Streamlit. Er kombiniert PostgreSQL-Filter, E5/Qdrant-Suche und die Auswahl durch
ein bereits installiertes Ollama-Modell.

**Aktueller Stand:** Alle 1.816 Katalogeinträge sind mit übereinstimmenden UUIDs
in PostgreSQL und Qdrant geladen. Text- und Seitenleistenfilter, die schrittweise
Präzisierung im Dialog sowie Produktvergleiche sind implementiert. LangGraph
steuert den Dialog und begrenzte Suchwiederholungen mit lokalen Ausführungsdiagnosen.
Die lokalen Prüfungen umfassten 167 Tests und Browser-Szenarien auf Russisch und
Englisch. Dies ist eine lokale Demo; der produktive Einsatz wurde nicht geprüft.

## Eigenständiger Dienst

Der CMS-unabhängige FastAPI-Dienst bietet persistente Dialoge, asynchrone Anfragen
und SSE. Streamlit verwendet jetzt HTTP.
[Integrations- und Startanleitung auf Englisch](docs/API.md#english-integration).
Im Repository bestanden 167 Tests, bei der unabhängigen Prüfung einschließlich
zusätzlicher Prüffälle 172. Die API wurde mit PostgreSQL, Qdrant und Ollama geprüft,
einschließlich idempotenter Wiederholungen, SSE-Wiederaufnahme sowie eines Neustarts
mit anschließendem Vergleich und der Suche nach günstigeren Produkten. Prüfungen
der Bereitstellung und ihre Grenzen sind lokal dokumentiert; eine öffentliche
Bereitstellung wird nicht behauptet.

## Benutzeroberfläche

![Englische Oberfläche: Filter und Suchergebnisse aus dem Katalog](assets/streamlit-demo.en.png)

Die englische Oberfläche mit tatsächlich abgerufenen Katalogergebnissen.
Produktnamen und Preise stammen unverändert aus dem historischen Katalog;
die Quellwährung ist nicht bestätigt. Die Anwendung unterstützt Russisch und
Englisch; diese deutsche README ergänzt keine deutsche Benutzeroberfläche.

## HTTP-API

Der eigenständige Dienst läuft unter `http://127.0.0.1:8080`. Verfügbar sind die
interaktive [Swagger UI](http://127.0.0.1:8080/docs), das
[OpenAPI-Schema](http://127.0.0.1:8080/openapi.json) sowie der
[API-Vertrag und die Integrationsanleitung auf Englisch](docs/API.md#english-integration).
Für die interaktive Dokumentation muss der Dienst lokal laufen.

Alle Endpunkte unter `/v1` benötigen `X-API-Key`. Nach dem Anlegen eines Dialogs
ist zusätzlich `Authorization: Bearer <session_token>` erforderlich. Zugangsdaten
gehören auf das Backend des CMS oder der Anwendung; Browser und mobile Clients
rufen ihr eigenes Backend auf.

| Methode | Pfad | Ergebnis |
|---|---|---|
| POST | `/v1/sessions` | 201: `session_id`, `session_token` |
| POST | `/v1/sessions/{id}/messages` | 202: `request_id` des Hintergrundauftrags |
| GET | `/v1/requests/{id}` | Status und Ergebnis oder Fehler |
| GET | `/v1/requests/{id}/events` | SSE-Ereignisse zu Status und Ausführungsschritten |
| DELETE | `/v1/sessions/{id}` | 204: einen nicht beschäftigten Dialog löschen |
| GET | `/healthz`, `/readyz` | Prozessstatus und Bereitschaft der Abhängigkeiten; ohne Zugangsdaten |

Legen Sie einen Dialog an und senden Sie dann beispielsweise diese Nachricht:

```json
{"text":"Show Samsung phones","language":"en","ui_changes":{},"client_request_id":"186d022d-fd12-46c7-8822-7466556735e6"}
```

Fragen Sie den Auftrag mit der zurückgegebenen ID ab oder abonnieren Sie SSE.
Mögliche Zustände sind `queued`, `running`, `completed` und `failed`. Ein
abgeschlossener Auftrag enthält `result.display_message` und `result.response`
mit Produkten, Filtern und Diagnosen. Verwenden Sie für jede neue Nachricht eine
neue UUID. Bei unklarem Übermittlungsergebnis wiederholen Sie die Anfrage mit
derselben UUID und unverändertem Inhalt. Mit `Last-Event-ID` lassen sich
SSE-Ereignisse fortsetzen, ohne einen weiteren Auftrag anzulegen.

## Architektur

### Eigenständiger Assistentendienst

Streamlit verwendet diese HTTP-API bereits. Website und mobile Anwendung werden
über ihr jeweiliges Backend angebunden; diese Clients sind geplant. FastAPI
speichert Aufträge und Dialoge in PostgreSQL. Ein Hintergrund-Worker führt den
LangGraph-Workflow aus. Dieser nutzt PostgreSQL-Filter, E5/Qdrant für die Suche
und das lokale Ollama-Modell.

![Architektur des HTTP-Assistentendienstes, englische Beschriftung](assets/service-architecture.svg)

### Zielarchitektur der Dienste

Das Diagramm zeigt die geplante Dienstearchitektur. Die Website ruft den
Assistenten sowie Katalog-, Bestell-, Kundenkonto- und weitere Dienste über deren
APIs auf. Der Assistent enthält einen LangGraph-Agentenworkflow und die RAG-Suche
mit Zugriff auf Qdrant, eine relationale Datenbank sowie interne oder externe
LLMs. Blau gestrichelte Pfeile zeigen Agentenaufrufe der Bestell- und Kundenkonto-APIs.

![Zielarchitektur der Dienste, englische Beschriftung](assets/architecture.svg)

Das Diagramm beschreibt künftige Dienstgrenzen. Die lokale Anwendung implementiert
Katalogaufbereitung, Import, gefilterte Suche und Dialoge. Die Anbindung von
Bestellungen und Kundenkonten sowie autonome Agenten sind zurückgestellt.

### Aktuelle Implementierung

Die Katalogaufbereitung prüft das Schema mit acht Spalten, erforderliche
Textfelder, positive ganzzahlige Speicherwerte, positive endliche Preise und das
Yes/No-Feld zur Anbieterbindung. Unbekannte Speicherwerte bleiben `null`.
Die ursprünglichen Zeichenfolgen bleiben in `raw_fields` erhalten.

Stabile UUIDs werden aus einer neutralen Katalogkennung und dem vollständigen
Produktnamen nach Unicode-, Leerraum- und Groß-/Kleinschreibungsnormalisierung
abgeleitet. Zeilenreihenfolge und Preisänderungen ändern die IDs nicht.
Modellzusätze, Speichervarianten und Farben im Namen bleiben erhalten.
Doppelte Identitäten werden abgewiesen, statt stillschweigend zusammengeführt zu werden.

```text
Local CSV -> validate rows -> cards with stable UUIDs -> catalog.json
```

Die Ausgabe ist ein einzelnes gewöhnliches JSON-Dokument: ein Array aus
Produktkarten. Die Aufbereitung prüft alle Zeilen, bevor sie
`var/prepared/catalog.json` ersetzt. Eine Wiederholung ersetzt diese Datei;
bei ungültiger Eingabe bleibt das vorherige Ergebnis erhalten. Es entstehen
keine Snapshots, Manifeste oder Versionsumschalter. Dieser Schritt berechnet
keine Embeddings und greift nicht auf Datenbanken zu.

Der Benchmark läuft als einzelner Python-Prozess auf der CPU. Er wählt vier
Datensätze für bekannte Suchziele aus und ergänzt weitere CSV-Zeilen zu einer
Stichprobe von 100 Einträgen. Jede Textkarte enthält den ursprünglichen Namen,
Marke, Modell, Speicher, Farbe, Anbieterbindung und Preis.

```mermaid
flowchart TD
    CSV["Kaggle CSV · version 1"] --> CHECK["Verify SHA-256"]
    CHECK --> SAMPLE["Select 100 records"]
    SAMPLE --> CARDS["Text cards · passage: prefix"]
    CARDS --> MODEL["multilingual-e5-small · CPU"]
    MODEL --> VECTORS["Normalized document vectors · 384 dimensions"]
    QUESTIONS["Four Russian queries · query: prefix"] --> MODEL
    MODEL --> QV["Normalized query vectors"]
    VECTORS --> RANK["NumPy dot product · top 5"]
    QV --> RANK
    RANK --> REPORT["JSON report · timings and results"]
```

Bei normalisierten Vektoren entspricht das Skalarprodukt der Kosinusähnlichkeit.
Der Benchmark hält die Stichprobenvektoren im Prozessspeicher. Der weiter unten
beschriebene separate Importbefehl speichert die Vektoren des gesamten Katalogs
in Qdrant. Modelldateien bleiben im Hugging-Face-Cache.

### Aktueller Ablauf der Anwendung

Der Assistent verwendet einen kompilierten LangGraph-`StateGraph`. Streamlit
ruft die HTTP-API auf; deren Worker führt `SearchService.handle` aus. Die Knoten
verarbeiten Absichten, prüfen Filter, stellen Rückfragen, vergleichen Produkte
und suchen im Katalog. SQL-, Vektor- und Modellzugriffe bleiben innerhalb des
Dienstes. Der aktuelle Graph:

```mermaid
flowchart TD
    UI[Streamlit / CMS backend] --> API[HTTP API: jobs and SSE]
    API --> EXEC[Background worker]
    EXEC --> P[Parse intent and merge filters]
    P -->|Clarify| C[Ask for clarification]
    P -->|Compare| DB[Read PostgreSQL product rows]
    P -->|Search| Q[Prepare semantic query]
    Q --> R[PostgreSQL filters → E5/Qdrant → cards]
    R -->|No SQL matches| F[Verify facts and return response]
    R -->|SQL candidates exist| S[Local LLM selection]
    S -->|First attempt| E[Local LLM evaluation]
    S -->|Second attempt| F
    E -->|Sufficient| F
    E -->|Insufficient| W[Validate rewritten query]
    W -->|New usable query| R
    W -->|Rejected rewrite| F
    DB --> F
    C --> F
```

Pro Nachricht sind höchstens zwei Suchläufe, acht tatsächliche Ollama-Aufrufe
einschließlich JSON-Korrekturen und eine gemeinsame Verarbeitungsfrist von
180 Sekunden erlaubt. Blockierende Schritte werden vor und nach ihrer Ausführung
geprüft. Ein festhängender Datenbank- oder Encoder-Aufruf wird dadurch nicht
garantiert hart abgebrochen. Suchfehler werden von leeren Ergebnissen unterschieden.
Kandidaten aus Suchwiederholungen werden anhand ihrer UUID dedupliziert und nach
Rang abwechselnd zusammengeführt, bevor die abschließende Auswahl von zehn auf
fünf erfolgt. Bewertungen verschiedener Suchanfragen werden nicht gemittelt.
Exakte Filter bleiben bei der Umformulierung unverändert. Der ursprüngliche
Wortlaut dient als Bezugspunkt. Lexikalische Prüfungen weisen hinzugefügte Zahlen,
erkannte widersprüchliche Bedingungen, Änderungen von Verneinungen und
Steuerzeichen zurück. Sie beweisen keine semantische Gleichwertigkeit.

Das Modell wählt zugelassene Katalog-IDs; die Anwendung zeigt aktuelle Fakten aus
der Datenbank an. Vergleiche führen keine Vektorsuche aus. Die API speichert den
Dialogzustand in PostgreSQL. Anfragen innerhalb eines Dialogs werden nacheinander
verarbeitet; verschiedene Dialoge bleiben unabhängig. Ein API-Neustart erhält
Dialoge und abgeschlossene Ergebnisse. Der zunächst eingeklappte Bereich
**Search execution** zeigt Knoten, Laufzeiten, Suchanfragen, Aufrufzahlen und
Abbruchgründe. Externes Tracing ist für diesen Workflow deaktiviert.

Diese Version nutzt einen Katalog und das installierte lokale Modell `qwen3:1.7b`.
Cross-Encoder, externe LLM-Anbieter, autonome Geschäftsaktionen und
Verkaufsstatistiken sind zurückgestellt. Die LangGraph-Orchestrierung verwendet
die [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api).

## Daten

[Smartphones Price Dataset](https://www.kaggle.com/datasets/juanmerinobermejo/smartphones-price-dataset),
Version 1, von Juan Merino. Die Datensatzseite nennt PC Componentes als Quelle
und die Apache-2.0-Lizenz. Die letzte Aktualisierung ist mit dem 18. April 2024 angegeben.

Dieser Datensatz dient als ursprünglicher Katalog des Projekts und für den
Embedding-Benchmark. Die CSV-Datei ist nicht im Repository enthalten. Laden Sie
sie von der oben verlinkten Datensatzseite herunter und speichern Sie sie lokal
unter `var/raw/smartphones.csv`.

Die CSV enthält 1.816 Einträge und acht Spalten: `Smartphone`, `Brand`, `Model`,
`RAM`, `Storage`, `Color`, `Free` und `Final Price`.

- RAM fehlt bei 483 Einträgen, der interne Speicher bei 25.
- Bei der Prüfung wurden keine vollständig identischen Zeilen gefunden.
- `Model` kann verschiedene Varianten zusammenfassen; der vollständige Name aus `Smartphone` muss erhalten bleiben.
- Angaben zu Kamera, Akku, Prozessor und Display fehlen.
- USD ist eine Projekteinstellung. Die Quellwährung ist nicht bestätigt.
  Ursprüngliche Beträge bleiben ohne Umrechnung erhalten und dürfen nicht als
  bestätigte USD-Preise dargestellt werden.

Der Benchmark liest die ursprüngliche CSV aus `var/raw/smartphones.csv` und
behandelt fehlende Speicherwerte als unbekannt. Die Preise beschreiben den
Quelldatensatz und keine aktuellen Angebote.

## Technologiestack

| Komponente | Technologie | Stand |
| --- | --- | --- |
| Laufzeit und Umgebung | Python 3.12, uv | Im Benchmark verwendet |
| Embeddings | Sentence Transformers, PyTorch CPU, multilingual-e5-small | Gesamter Katalog lokal kodiert |
| Rangfolge der Stichprobe | NumPy | Im Benchmark verwendet |
| Codeprüfungen | Ruff | Konfiguriert und geprüft |
| Relationale Datenbank | PostgreSQL 18.7 | Läuft lokal; SQL-Zugriff und Datenpersistenz geprüft |
| Vektordatenbank | Qdrant 1.20.2 | Läuft lokal; API, Suche und Datenpersistenz geprüft |
| Weboberfläche | Streamlit | Lokale Browser-Szenarien geprüft |
| Abschließende Auswahl | Lokale Ollama qwen3:1.7b | Lokale Auswertung bestanden; Grenzen siehe unten |

## Starten

Der Benchmark wurde unter Linux mit Python 3.12 geprüft. Installieren Sie
[uv](https://docs.astral.sh/uv/) und führen Sie im Projektverzeichnis aus:

```bash
uv sync --locked --dev
```

### Lokaler Einkaufsassistent

Laden Sie zunächst den lokalen Katalog in PostgreSQL und Qdrant. Starten Sie dann
das bereits installierte Ollama-Modell `qwen3:1.7b` lokal. Das Herunterladen von
Modellen gehört nicht zu dieser Projekteinrichtung. Starten Sie anschließend
API und Oberfläche:

```bash
uv run --locked uvicorn smartphone_shopping_assistant.api:create_app --factory --host 127.0.0.1 --port 8080
# In another terminal, with SSA_API_KEY configured in .env:
uv run --locked streamlit run app.py --server.address 127.0.0.1 --server.port 8501
```

Öffnen Sie http://127.0.0.1:8501 oder http://127.0.0.1:8501/?lang=en für Englisch.
Die Sprachauswahl **Language** in der Seitenleiste wechselt zwischen Englisch
und Russisch, ohne den Dialog zu löschen. Suchen und präzisieren Sie im Chat;
setzen Sie explizite Filter für Marke, Preis, RAM, internen Speicher und fehlende
Anbieterbindung in der Seitenleiste. Die Schaltflächen suchen günstigere
Ergebnisse oder vergleichen die ersten beiden Treffer. Die Oberfläche nutzt
ausschließlich Katalogfakten aus PostgreSQL. Unbekannte Speicherwerte erscheinen
als Strich. USD ist die Projektwährung; die Quellwährung ist nicht bestätigt,
eine Umrechnung erfolgt nicht. Fehler des Modells, der Datenbank oder von Qdrant
erzeugen eine neue Fehlermeldung. Für die Antwortzeit des lokalen Modells gibt
es noch keine gemessene Garantie in der Oberfläche. Jeder Dialogaufruf hat eine
Verarbeitungsfrist von 180 Sekunden. Cross-Encoder, externe LLMs, Bestellungen
und Favoriten sind zurückgestellt.

Vergleichen Sie die Suche mit der lokalen Auswahl anhand derselben 30 aus dem
Katalog abgeleiteten Fälle:

```bash
uv run --locked python -m smartphone_shopping_assistant.evaluation --llm
```

Der lokale Bericht `var/evaluation/report.md` enthält beide Modi, Modell und
Optionen, Laufzeiten bei kaltem und warmem Start, RSS, Fehler und
Schwellenwertprüfungen. Suchanfragen und Bericht bleiben außerhalb der
Versionsverwaltung. Nicht unterstützte Attribute führen im Dialog zu Rückfragen;
für sie liegen keine Relevanzbewertungen in der Suchauswertung vor.

Prüfungen von LangGraph v0.3: 156 Tests einschließlich isolierter
PostgreSQL-Integration sowie Ruff, Formatierung, Lock-Prüfung und Offline-Build
bestanden. Die unabhängige Prüfung fand Probleme bei der Einordnung verspäteter
Fristüberschreitungen, unsicheren Suchumformulierungen und gleichzeitigen
Aktualisierungen innerhalb eines Dialogs. Korrekturen wurden erneut geprüft.
Browser-Prüfungen umfassten RU/EN-Diagnosen, Suche, Vergleich und günstigere Treffer.

Der Vergleich mit 30 Dialogfällen stellte Commit `23869c7` dem LangGraph-Workflow
bei `b22953e` gegenüber: nDCG@5 betrug in beiden Fällen 0.953, ohne technische
Fehler oder Filterverletzungen. Die p50/p95-Laufzeiten vollständiger Nachrichten
stiegen von 34.6/47.3 s auf 51.4/59.0 s. Der Graph nutzte in diesem Lauf höchstens
vier Ollama-Aufrufe und einen Suchlauf. Ein Qualitätsgewinn durch Wiederholungen
wurde nicht nachgewiesen. Beide Versionen stellten bei einer positiven
Speicheranfrage eine unnötige Rückfrage. Der Fehler bei der Abgrenzung von
Satzteilen wurde anschließend in `37ba845` behoben und separat in Tests sowie in
der laufenden Oberfläche geprüft. Der vollständige Vergleich wurde nach dieser
begrenzten Korrektur nicht wiederholt. Die 24 positiven Fälle sind nur teilweise
hinsichtlich Relevanz bewertet. Dies ist eine kleine lokale Prüfung und kein
allgemeiner Nachweis der Empfehlungsqualität. Rohdaten und Berichte bleiben
außerhalb der Versionsverwaltung.

Frühere Prüfung von v0.2 am 27. November 2026: 123 Tests einschließlich isolierter
Integrationstests sowie Ruff, Formatierung, Lock-Prüfung und Offline-Build
bestanden. Ein Szenario in der laufenden Oberfläche prüfte Textsuche,
Präzisierung, Seitenleistenfilter, Vergleich, leere und nicht unterstützte
Anfragen sowie die Wiederherstellung nach einem Qdrant-Ausfall.

Die vergleichende Auswertung umfasste 30 Fälle mit 29 unterschiedlichen
Suchtexten, ohne Fehler, Filterverletzungen oder fälschlich leere Ergebnisse.
Bei 24 positiven, bewerteten Fällen lag nDCG@5 bei 0.928 für die Suche und 0.958
nach der lokalen LLM-Auswahl. Die Laufzeit von Suche plus Auswahl im warmen
Zustand betrug p50 15.8 s / p95 23.3 s. Die Absichtserkennung der Oberfläche kommt
zusätzlich hinzu. Die kleine, nur teilweise bewertete Stichprobe belegt keine
allgemeine Empfehlungsqualität. Rohfälle, Modellantworten und Berichte bleiben lokal.

### Lokales PostgreSQL

PostgreSQL ist in `docker-compose.yml` mit `postgres:18.7-bookworm` konfiguriert.
Der Host-Endpunkt ist `127.0.0.1:5432`; Datenbank und Benutzer heißen standardmäßig
`smartphones`. Andere Compose-Dienste verbinden sich mit `postgres:5432`.

Falls noch keine lokale `.env` existiert, kopieren Sie vor dem Containerstart
`.env.example` nach `.env` und setzen Sie ein nicht leeres `POSTGRES_PASSWORD`.
Dort können Sie auch `POSTGRES_DB`, `POSTGRES_USER` und `POSTGRES_PORT` ändern.
`.env` ist von Git ausgeschlossen.

```bash
test -f .env || cp .env.example .env
# Set POSTGRES_PASSWORD in .env before continuing.
docker compose config --quiet
docker compose up -d --wait postgres
docker compose exec postgres sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT 1;"'
```

Der Healthcheck verwendet `pg_isready`. Daten liegen lokal in `var/postgres/`,
das von Git ausgeschlossen ist. PostgreSQL 18 bindet diesen Ordner unter
`/var/lib/postgresql` ein. Die Initialisierungseinstellungen gelten bei leerem
Datenverzeichnis; spätere Änderungen an `.env` ändern keine bereits vorhandenen
Datenbank-Zugangsdaten. Siehe die
[offizielle Image-Dokumentation](https://github.com/docker-library/docs/blob/master/postgres/README.md).

Die lokale Prüfung war erfolgreich: Der Container ist gesund, SQL-Zugriff über
TCP mit Passwortprüfung funktioniert, und ein Prüfeintrag blieb nach dem
Neuanlegen des Containers erhalten. Das Prüfschema wurde anschließend entfernt.
Der Katalogimport legt `public.products` an; die Anwendung liest daraus exakte
Filter und aktuelle Produktfakten.

### Lokales Qdrant

Qdrant läuft in Docker unter `http://127.0.0.1:6333` mit `qdrant/qdrant:v1.20.2`.
Starten Sie mit der oben beschriebenen `.env` den Dienst und prüfen Sie
Bereitschaft und Collections:

```bash
docker compose up -d qdrant
curl --fail --silent --show-error http://127.0.0.1:6333/readyz
curl --fail --silent --show-error http://127.0.0.1:6333/collections
```

Daten liegen unter `var/qdrant/storage/`, sind nach `/qdrant/storage` eingebunden
und von Git ausgeschlossen. Die lokale Prüfung umfasste `/healthz`, `/readyz`,
das Schreiben und Lesen von drei synthetischen dreidimensionalen Vektoren mit
Payloads sowie die Suche nach nächsten Nachbarn. Einträge und Suchergebnisse
blieben nach dem Neuanlegen des Containers erhalten. Die Test-Collection wurde
anschließend gelöscht; der vollständige Katalog liegt separat in `smartphones`.

### Katalogaufbereitung und Embedding-Benchmark

Laden Sie die CSV von der Datensatzseite nach `var/raw/smartphones.csv` herunter
und bereiten Sie sie auf:

```bash
uv run --locked python -m smartphone_shopping_assistant.prepare
```

Das Ergebnis ist `var/prepared/catalog.json`. Jede Karte enthält `id`, `text`,
typisierte Eigenschaften, `price` und unveränderte `raw_fields`.
`currency_status=user_selected`, `source_currency=null` und
`conversion_applied=false` unterscheiden die Projekteinstellung von der
Quellwährung. Mit `--input /path/to/file.csv --output /path/to/catalog.json`
verwenden Sie andere lokale Pfade.

### Katalog in PostgreSQL und Qdrant laden

Starten Sie beide Datenbanken wie oben beschrieben. Bereiten Sie
`var/prepared/catalog.json` vor und speichern Sie das festgelegte Modell mit dem
unten beschriebenen Embedding-Benchmark im Cache. Führen Sie dann aus:

```bash
uv run --locked python -m smartphone_shopping_assistant.ingest
```

Der Befehl liest `.env`; Umgebungsvariablen haben Vorrang. Zusätzlich zu den oben
genannten PostgreSQL-Einstellungen ist `POSTGRES_HOST` standardmäßig
`127.0.0.1`, `QDRANT_URL` standardmäßig `http://127.0.0.1:6333`.
`--input /path/to/catalog.json` wählt einen anderen aufbereiteten Katalog.
Der Import nutzt das zwischengespeicherte Modell offline.

Alle Karten werden geprüft, bevor Verbindungen geöffnet werden. Sämtliche
normalisierten 384-dimensionalen Embeddings werden vor Schreibzugriffen auf den
Katalog berechnet und geprüft. Karten erhalten das Präfix `passage: ` und nutzen
die im Benchmark festgelegte Modellrevision.

`public.products` speichert alle aufbereiteten Felder mit der UUID als
Primärschlüssel. Preise verwenden PostgreSQL-`NUMERIC` und Python-`Decimal` aus
der ursprünglichen Preiszeichenfolge in `raw_fields`. Fehlende RAM- und
Speicherwerte bleiben `NULL`. Die mitgelieferte Datei `products.sql` initialisiert
die Tabelle; inkompatible bestehende Schemata werden abgewiesen.

Die Qdrant-Collection `smartphones` verwendet 384-dimensionale Vektoren mit
Kosinusähnlichkeit und denselben UUIDs. Payloads enthalten Kartentext, Modellname
und Revision; numerische Eigenschaften bleiben in PostgreSQL. Schreibzugriffe
verwenden Upsert: Wiederholungen aktualisieren vorhandene Einträge. Zusätzliche
IDs, inkompatible Vektoreinstellungen oder eine andere Modellrevision verursachen
einen Fehler. Der Import löscht keine Produkte und erstellt Collections nicht neu.

PostgreSQL-Schreibzugriffe werden in einer Transaktion abgeschlossen, danach
folgen die Qdrant-Uploads. Es gibt keine gemeinsame Transaktion für beide
Speicher. Ein unterbrochener Qdrant-Upload kann deshalb ein Teilergebnis
hinterlassen. Der Befehl meldet einen Fehler; derselbe Befehl repariert den
Zustand bei erneuter Ausführung. Ein erfolgreicher Abschluss erfordert
übereinstimmende ID-Mengen und Anzahlen, sämtliche gespeicherten Produktwerte,
Payloads und Vektoren sowie eine technische Prüfung der Nachbarschaftssuche.

Lokale Prüfung des vollständigen Katalogs am 27. November 2026: Beide Datenbanken
enthalten 1.816 Einträge mit identischen UUID-Mengen. Zwei vollständige
Importläufe dauerten 195.19 s und 86.40 s; Laden und Kodieren des Modells
beanspruchten davon 192.07 s und 84.71 s. Dies sind einzelne lokale Messungen,
kein Durchsatzbenchmark. Der vollständig gespeicherte Inhalt stimmte nach der
Wiederholung überein. Sämtliche Preise und Rohfelder entsprachen der Quell-CSV;
483 fehlende RAM-Werte und 25 fehlende Speicherwerte blieben `NULL`.
Technische Suchprüfungen messen keine allgemeine Suchqualität.

### Separater Embedding-Benchmark

Starten Sie den separaten Embedding-Benchmark:

```bash
uv run --locked python scripts/benchmark_embeddings.py
```

Der Benchmark liest die vorhandene lokale CSV, ohne sie herunterzuladen oder zu
ändern. Bei der ersten Modelleinrichtung werden ungefähr 0,5 GB Modell- und
Tokenizerdateien heruntergeladen. Modellrevision und CSV-Prüfsumme sind im Skript
festgelegt.

Das Skript verwendet zwei CPU-Threads, eine Batchgröße von 16 und normalisierte
Embeddings. Dokumente erhalten `passage:`, Fragen `query:`, gemäß den
[Modellhinweisen](https://huggingface.co/intfloat/multilingual-e5-small).
Netzzugriff ist nur für noch nicht zwischengespeicherte Modelldateien oder
Metadaten des Modell-Hubs erforderlich. CSV-Lesen und Embedding-Berechnung
laufen lokal. Mit `HF_HUB_OFFLINE=1` verwenden Sie das zwischengespeicherte Modell
ohne Netzzugriff. Das Skript startet weder Qdrant noch erzeugt es LLM-Antworten.

## Benchmark-Ergebnisse

Erste lokale Messung am 26. November 2026, Moskauer Zeit,
lokal als `var/benchmarks/embedding-sample-initial.json` gespeichert:

| Messung | Ergebnis |
| --- | --- |
| 100 Karten, drei Durchläufe | 3.15 s / 3.08 s / 3.21 s |
| Embedding einer Suchanfrage, Median aus 20 Messungen | 12.8 ms |
| Embedding einer Suchanfrage, p95 | 17.4 ms |
| Maximaler RSS des Prozesses | 873 MiB |
| Neuer Prozess: Imports + Laden des Modells aus dem Cache + eine Anfrage | 14.8 s |
| Erwartetes Modell auf Rang eins | 4 von 4 Beispielanfragen |

Die Prüfung im neuen Prozess verwendete Modelldateien aus dem Cache und den
Hugging-Face-Offlinemodus. Die vier Suchanfragen haben bekannte Treffer in der
gewählten Stichprobe. Diese Ergebnisse prüfen Laufzeit und Funktion, keine
allgemeine Suchqualität. Die Anfragezeiten schließen Datenbankabruf und
Antwortgenerierung aus. Die im Bericht genannte Verarbeitungszeit für den
gesamten Katalog ist eine lineare Schätzung, kein gemessener Import.

Das Skript schreibt `var/benchmarks/embedding-sample.json` mit Stichprobennamen,
Modellrevision, Quellprüfsumme, Laufzeiten und den ersten fünf Treffern.

## Dateien und Prüfungen

| Pfad | Zweck |
| --- | --- |
| [scripts/benchmark_embeddings.py](scripts/benchmark_embeddings.py) | Lokales CSV-Lesen und Stichprobenbenchmark |
| [src/smartphone_shopping_assistant/prepare.py](src/smartphone_shopping_assistant/prepare.py) | CSV-Prüfung, stabile IDs und JSON-Aufbereitung |
| [src/smartphone_shopping_assistant/ingest.py](src/smartphone_shopping_assistant/ingest.py) | Offline-Embeddings, Upserts und Prüfung beider Datenspeicher |
| [src/smartphone_shopping_assistant/products.sql](src/smartphone_shopping_assistant/products.sql) | Anfängliches Schema der Produkttabelle |
| [tests/test_ingest.py](tests/test_ingest.py) | Synthetische Prüfungen der Validierung und Collection-Kompatibilität |
| [tests/test_ingest_integration.py](tests/test_ingest_integration.py) | Optionale PostgreSQL-Prüfungen für Rollback, unterbrochene Uploads und Wiederholungen |
| [tests/test_prepare.py](tests/test_prepare.py) | Prüfungen für Validierung, stabile Identitäten und Wiederholbarkeit |
| [app.py](app.py) | Streamlit-Chat, Filter, Produktkarten und Vergleich |
| [src/smartphone_shopping_assistant/dialogue.py](src/smartphone_shopping_assistant/dialogue.py) | Dialogzustand, Präzisierung und Vergleichsdienst |
| [src/smartphone_shopping_assistant/search.py](src/smartphone_shopping_assistant/search.py) | Qdrant-Suche mit PostgreSQL-Vorfilterung |
| [src/smartphone_shopping_assistant/llm.py](src/smartphone_shopping_assistant/llm.py) | Begrenzte lokale Absichtserkennung und Kandidatenauswahl |
| [src/smartphone_shopping_assistant/evaluation.py](src/smartphone_shopping_assistant/evaluation.py) | Vergleichende lokale Auswertung und Metriken |
| [pyproject.toml](pyproject.toml) | Abhängigkeiten und Konfiguration der Codeprüfungen |
| [uv.lock](uv.lock) | Festgelegte Abhängigkeitsversionen |
| `var/raw/` | Heruntergeladene Quell-CSV; von Git ausgeschlossen |
| `var/benchmarks/` | Lokale Berichte; von Git ausgeschlossen |
| `var/prepared/` | Aufbereitete catalog.json; von Git ausgeschlossen |

```bash
uv run --locked ruff check app.py scripts src tests
uv run --locked ruff format --check app.py scripts src tests
uv lock --check
uv run --locked pytest -q
```

Der Benchmark prüft Vektordimensionen, endliche Werte und Einheitsnormen.
Die Aufbereitungstests prüfen fehlende Werte, ungültige Zahlen, doppelte
Identitäten, stabile IDs, Wiederholungen und den Erhalt der Ausgabedatei bei
Validierungsfehlern. Quelldaten, Modellgewichte, lokale Berichte und die
Python-Umgebung sind von Git ausgeschlossen.

Für die PostgreSQL-Integrationstests verwenden Sie die lokale `.env` und einen
Datenbankbenutzer mit der Berechtigung, Datenbanken anzulegen:

```bash
SSA_RUN_INTEGRATION=1 uv run --locked pytest -q
```

Diese Tests erstellen und entfernen temporäre Datenbanken mit dem Präfix
`ssa_ingest_test_*` und verwenden synthetische Karten mit einem Qdrant-Client im
Arbeitsspeicher. Sie ändern die Katalogdatenbanken nicht. Der vollständige
Katalogimport wird separat gegen die laufenden Dienste geprüft.
