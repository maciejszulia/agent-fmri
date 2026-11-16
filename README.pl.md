# agent-fmri

Program agent-fmri pokazuje na żywo pracę sesji Claude Code i subagentów jako obraz mózgu w stylu fMRI. Strona odświeża obraz co 1 s.

Wersja angielska: [README.md](README.md).

- Lewa półkula to Opus: liczenie, pomiar, kod.
- Prawa półkula to Fable: plan, decyzja, odbiór pracy.
- Program to 1 plik w Pythonie. Program używa tylko biblioteki standardowej.

## Słownik

| Termin | Definicja | Słowa zakazane |
|---|---|---|
| zdarzenie | Blok z wpisu `assistant` (typ `thinking`, `text` albo `tool_use`) albo prompt z wpisu `user`. | „akcja”, „krok” |
| region | System mózgu z mapy systemów, który dostaje zdarzenia albo sygnał stały. | „obszar”, „moduł” |
| aktywacja | Suma wag zdarzeń regionu, która zanika wykładniczo w czasie. | „poziom”, „intensywność” |
| półokres | Czas, po którym aktywacja spada do połowy wartości. | „czas zaniku” |
| kolektor | Część programu, która czyta nowe linie transkryptów co 1 s. | „parser”, „crawler” |

## Uruchomienie

Wykonaj każdy krok w tej kolejności:

1. Uruchom serwer: `python3 agent_fmri.py`.
2. Otwórz w przeglądarce adres http://127.0.0.1:8777/.

Opcja `--port` zmienia port serwera. Opcja `--host` zmienia adres serwera. Domyślny adres to `127.0.0.1`.

Jeżeli adres serwera jest inny niż `127.0.0.1`, `localhost` albo `::1`, to program wypisuje ostrzeżenie. Każdy klient z dostępem do portu widzi nazwy sesji i nazwy narzędzi.

Wersja sprawdzona: Python w wersji 3.14, system Linux.

## Strona

Strona pokazuje 5 elementów:

- nagłówek: nazwa regionu z największą aktywacją i nazwa aktywnej półkuli;
- przekrój osiowy mózgu w konwencji neurologicznej: lewa półkula stoi po lewej stronie, przód mózgu stoi u góry;
- tabela aktywacji: każda aktywacja jako liczba w kolumnach L, R i „Razem”;
- 15 najnowszych zdarzeń: godzina lokalna, sesja, model, narzędzie, region;
- tabela sesji oraz 2 paski limitu: 5 h i 7 d.

Każdy region zdarzeń to plama w skali kolorów „hot”: czarny, czerwony, żółty, biały. Pień mózgu i podwzgórze mają osobną skalę: czarny, niebieski, cyjan. Każda struktura linii środkowej to 1 plama: pień mózgu, podwzgórze, wzgórze, ciało modzelowate.

## Dane wejściowe

Program tylko czyta pliki z tabeli.

| Plik | Pola |
|---|---|
| `~/.claude/sessions/*.json` | `name`, `pid`, `sessionId`, `status`, `updatedAt` |
| `~/.claude/projects/*/<sessionId>.jsonl` | `type`, `timestamp`, `isMeta`, `message.model`, `message.content` |
| `~/.claude/projects/*/<sessionId>/subagents/agent-*.jsonl` | pola z wiersza 2 |
| `~/.claude/projects/*/<sessionId>/subagents/agent-*.meta.json` | `description`, `finished` |
| `~/.claude/rate_limits.json` | `five_hour` i `seven_day`: `used_percentage`, `resets_at` |

Kolektor czyta co 1 s tylko linie, które przybyły od poprzedniego odczytu. Przy starcie kolektor pomija zdarzenia starsze niż 120 s. Przy starcie kolektor czyta co najwyżej 4 MiB z końca każdego transkryptu.

- Jeżeli linia JSON jest uszkodzona, to kolektor pomija linię.
- Jeżeli plik jest nieobecny, to kolektor pomija plik.
- Jeżeli plik jest krótszy niż przy poprzednim odczycie, to kolektor czyta ponownie końcowe 4 MiB pliku.

## Reguły

Każdy blok `thinking`, `text` albo `tool_use` z wpisu `assistant` daje 1 zdarzenie. Wpis `user` z tekstem daje 1 zdarzenie. Blok `tool_result` nie daje zdarzenia. Kolektor pomija wpis `user` z polem `isMeta` równym `true`.

Kolektor przypisuje zdarzenie do regionu według pierwszej pasującej reguły. Numer regionu pochodzi z mapy systemów mózgu.

| Reguła | Warunek | Region |
|---|---|---|
| 0 | wpis `user` z tekstem | wzgórze (3) |
| 1 | blok `thinking` | kora przedczołowa (8) |
| 2 | blok `text` | ośrodki mowy (13) |
| 3 | narzędzie `AskUserQuestion`, `ExitPlanMode`, `EnterPlanMode` albo nazwa narzędzia z członem `work_state` | kora przedczołowa (8) |
| 4 | narzędzie `Agent`, `SendMessage` albo `ListAgents` | ciało modzelowate (14) |
| 5 | narzędzie `CronCreate`, `CronDelete`, `CronList`, `Skill` albo `ScheduleWakeup` | jądra podstawy (9) |
| 6 | nazwa narzędzia z członem `claude-mem` | hipokamp (5) |
| 7 | narzędzie `Read`, `Grep`, `Glob`, `WebFetch`, `WebSearch`, `ToolSearch` albo nazwa narzędzia z początkiem `mcp__` | kora czuciowa (4) |
| 8 | narzędzie `Edit` albo `Write`; ścieżka zawiera `/memory/`, `CLAUDE.md` lub `AGENTS.md` | neuroplastyczność (16) |
| 9 | narzędzie `Edit` albo `Write`; ścieżka zawiera `/dziennik/` | hipokamp (5) |
| 10 | narzędzie `Edit` albo `Write`; ścieżka zawiera `silverbullet/space` | kora nowa (7) |
| 11 | narzędzie `Edit`, `Write` albo `NotebookEdit` z inną ścieżką | kora ruchowa (18) |
| 12 | narzędzie `Bash`; komenda zawiera słowa `git push`, `gh`, `glab`, `curl` lub `ssh` | ciało modzelowate (14) |
| 13 | narzędzie `Bash`; komenda zawiera słowo `selftest`, `pytest`, `test`, `pklint` lub `lint` | móżdżek (10) |
| 14 | narzędzie `Bash`; komenda zawiera słowo `ntfy` | ciało migdałowate (11) |
| 15 | narzędzie `Bash` z inną komendą oraz każde inne narzędzie | kora ruchowa (18) |

Region 2 i region 1 dostają sygnał stały w skali od 0 do 1 włącznie:

- podwzgórze (2) pokazuje zużycie limitu okna 5 h;
- pień mózgu (1) pokazuje liczbę sesji „busy” podzieloną przez liczbę sesji.

Regiony 6, 12, 15 i 17 nie mają reguły. Strona rysuje regiony 6, 12, 15 i 17 jako ciemne plamy z przerywanym obrysem.

## Półkule i zanik

- Jeżeli nazwa modelu zawiera człon „fable”, to zdarzenie zasila prawą półkulę wagą 1.
- Jeżeli nazwa modelu zawiera człon „opus”, to zdarzenie zasila lewą półkulę wagą 1.
- Zdarzenie każdego innego modelu zasila każdą półkulę wagą 0,5.

Aktywacja regionu w półkuli spełnia wzór:

$$a(t) = \sum_i w_i \cdot 2^{-(t - t_i)/T}$$

- $a(t)$: aktywacja regionu w chwili $t$, liczba bez jednostki.
- $t$: chwila odczytu, s.
- $t_i$: chwila zdarzenia $i$, s.
- $w_i$: waga zdarzenia $i$ w półkuli: 1; 0,5; 0.
- $T$: półokres, 15 s.

Plama struktury linii środkowej pokazuje sumę aktywacji obu półkul. Jeżeli aktywacja plamy wynosi co najmniej 8, to strona rysuje plamę na biało. Regiony 1 i 2 używają skali od 0 do 1 włącznie.

## Adresy serwera

| Ścieżka | Treść |
|---|---|
| `/` | strona |
| `/events` | Server-Sent Events: 1 ramka JSON na 1 s; serwer zamyka połączenie po 5 ramkach, a przeglądarka łączy się ponownie po 1 s |
| `/state` | JSON z polami ramki `/events` jako 1 odpowiedź, do testów |

Każda odpowiedź ma nagłówek `Cache-Control: no-store`.

Jeżeli nagłówek `Host` wskazuje inny adres niż adres serwera, `127.0.0.1`, `localhost` albo `::1`, to serwer odpowiada kodem 403. Kod 403 blokuje atak DNS rebinding. Jeżeli opcja `--host` ma wartość `0.0.0.0` albo `::`, to serwer pomija kontrolę nagłówka `Host`.

## Prywatność

Kolektor czyta argumenty narzędzia tylko do klasyfikacji zdarzenia. Strona i każda odpowiedź serwera zawierają tylko 7 rodzajów pól:

- godzina;
- nazwa sesji albo opis subagenta;
- model;
- rodzaj bloku;
- nazwa narzędzia;
- region;
- liczby.

Program wypisuje w logu tylko adres serwera, ostrzeżenie o adresie i nazwę typu błędu. Strona wstawia nazwę sesji, opis subagenta i nazwę narzędzia przez `textContent`. Kolektor nie czyta plików `*.key` z katalogu `~/.claude/sessions/`.

## Kontrola

Uruchom kontrolę: `python3 agent_fmri.py --selftest`. Kod wyjścia 0 oznacza sukces każdej kontroli.

Kontrola sprawdza 4 rzeczy:

1. klasyfikację: co najmniej 1 przypadek na każdą regułę;
2. zanik: wartość po 15 s równa się połowie wartości początkowej z tolerancją 1 %;
3. filtr prywatności: stan po zdarzeniu `Bash` z komendą `git push secret-token` nie zawiera ciągu `secret-token`;
4. parser: uszkodzona linia JSON nie zatrzymuje programu.

## Licencja

Licencja MIT. Treść licencji zawiera plik [LICENSE](LICENSE).
