# Answers of the fare source

Real answers of Kiwi.com's MCP server to requests in the format of SkyWatch, received on a GitHub-hosted runner on
2026-12-22 and cut down to a few itineraries. The frame, the field order and the text copy of the content are as the
server sent them; the booking links are made up. Nothing in the tests asks the server.

| File | JSON-RPC id | Search | Itineraries |
|---|---|---|---|
| `initialize.txt` | 1 | the first message of a session (its instructions are cut to one sentence) | |
| `search_long_weekend.txt` | 10 | Reykjavik, long weekends | two on the same dates, one from BWI, one that leaves from EWR and comes back to BWI |
| `search_after_graduation.txt` | 7 | Delhi, 11 days or more after graduation | one with a stop each way that lands at home a day after it took off, two nonstop |
| `search_hidden_city.txt` | 9 | Tokyo, Mar 4 to 14, 2027 | two that are home in time, one that is home a day late, one hidden-city ticket |
| `search_empty.txt` | 30 | Havana | none |
| `search_past.txt` | 29 | dates in the past | none, with an error text |
