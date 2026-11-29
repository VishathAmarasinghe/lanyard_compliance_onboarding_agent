"""People: candidates and placements written from the app (SPEC-31 build 3, ADR-0048).

`records` holds the one identity path (encrypt and keyed-hash an identity number, find a returning
person by that hash, link the new placement to their last one) shared with the roster importer;
`rpc` answers the API's `rpc.people` requests with it.
"""
