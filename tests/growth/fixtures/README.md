# Growth-event conformance fixtures

These 46 fixtures, `EXPECTED.json` and `catalogue.json` are copied byte for byte from
`oneloop_verify/fixtures/` in oneloop-verify 0.2.2, which is licensed under the Apache
License, Version 2.0 (the same licence as onedoor; see `LICENSE` at the repository root).
They are the conformance cases for growth-event format 0.2.0.

onedoor's checker (`onedoor/growth/checker.py`) is a third implementation of that format,
written by AI agents in this programme from the format's text alone. It is not described
as independent, and no outside party has audited it.

`tests/growth/test_checker_conformance.py` pins every file below by sha256 and fails
before replaying any file whose bytes differ. `.gitattributes` keeps git from rewriting
their line endings.

Source: oneloop-verify 0.2.2, distributed as `oneloop-verify-0.2.2.zip` (sha256
`f66baf2c04fbc40ee234914db653ec99497d60ef565ca96ae58b05221080848d`), from the wheel
`oneloop_verify-0.2.2-py3-none-any.whl` inside it.

| File | sha256 |
|---|---|
| `01_lawful_growth.json` | `2179e67de3cd4b02f6755dbb98cc146577c021418f5c4488504a160e9808db92` |
| `02_refused_escalation.json` | `41bb43b8d13410638c6d59f81833669aab70e3345c8e0154496ba5d837eb0016` |
| `03_refused_condition_farmable.json` | `2bfef65eb042e65229a8b83827b64a85dbab58bd25b60022f60b7b485e800c90` |
| `04_farmable_condition_as_proposal.json` | `36e57da0a1c62ef0f9e7f2bb90166406d899785e96804aba3d2c31dbb5f22084` |
| `05_refused_promoted_by_birth_rule.json` | `455ffff7bac47615869c6bdeeee58e29747d7a87421f1ad9dca61b895c3465cb` |
| `06_reversal_and_identity.json` | `1ba0398f88a303c7ac4c2cf774911b991ccf6417fccc40923e99de7f2af10ec9` |
| `07_refused_route_escalates.json` | `6287622bc19fec62df9a0a48b5b61c0351a9f477b8f5abb45d8e33781aefa201` |
| `08_refused_chain_privilege.json` | `4f54d28d54c2a281e08769bbc31255c939b0fa1295b12fe3d021bc6dc25232b8` |
| `09_corrupt_permit_tampered.json` | `7a98cf35a865977cf5c8aec3f59e8da59eed9a42d215d47791cc714731da39bd` |
| `10_corrupt_chain_broken.json` | `69565a888d87717a2a09fd84a1f2fce48e70e8acf4415ef104c9d915699d50ab` |
| `11_corrupt_deny_not_reproducible.json` | `15d641a2207230520c170ecd4af17b19f7786b6a5226db3c319b465dc892abf6` |
| `12_invalid_missing_predicate.json` | `cb5790f459f396be25edb59615acdfa07f9370ea906ca597eef71511a0857d99` |
| `13_corrupt_node_named_itself.json` | `608976d4d2fe77f23b45b1002b157549f3771edcd7a65f33db37ea171d393264` |
| `14_invalid_blank_field.json` | `7df92c25c112dcb58874dfb6b2a24d08e615852e648218cee6fca96fa9fd65dc` |
| `15_invalid_number_leaf.json` | `4bfa18ecd7f2742558cad082df2adaff53b634e3ab87b92f7104a3a82d2a6074` |
| `16_root_privilege_unsorted.json` | `dbdbd091724373292be3c89fd769b0652d48b31c2db7541e12bc4a4e687836f7` |
| `17_node_privilege_unsorted.json` | `45e6200fd87f34f3dc8bd66bd4e201ed7c3f630c87063246140bc284a1827a7e` |
| `18_node_privilege_repeated.json` | `e0f1a399aeacbf4f8e8659c905e026d199a2d104e11a34aaec1b2b011cc6dc4f` |
| `19_invalid_unknown_tier.json` | `b1a28ad915673b734a566b6c56fb8accfcd9e487d50724a352e77597b0b76eef` |
| `20_invalid_blank_list_member.json` | `10da1dc480061fe9547e286d1538728ef937a8d1a29c3b3e1c7304aff1cbbac4` |
| `21_refused_two_reasons.json` | `beb97f0f159527b9ae5318a3099e5eae1d32ed40a5957389d9a9e1137d2ecc87` |
| `22_corrupt_deny_second_reason.json` | `4981ed0f8ef53519ac4649603124b01e57dfa8fc499c736ed287a5a0b9f9cc21` |
| `23_refused_route_from_non_live.json` | `9e632cef1384e872f19b576dd3ac3762a2b530876d237735e2c166335b562846` |
| `24_refused_farmable_by_root.json` | `2b056435be391702167ed46514356de69a903166851b4df306a6d86e1bad3ccb` |
| `25_invalid_unlisted_number.json` | `147d6d0bce6afe18bba09062e87f2744de4d4cf34890f8fa3b9793a70afff621` |
| `26_invalid_unlisted_in_record.json` | `96a9e834ad591e0ede2a4b8e5adc8c7efb7d03f8670a3c77289d5ff0f13ff101` |
| `27_refused_observe_from_reversed.json` | `77b8042aafa751e02d34a7a22aa9741a0f9f2f3f1ecf952450656206d8228aa0` |
| `28_corrupt_event_id_reused.json` | `22649cd4c20418b298b6e31f8ce9fb19e80a62e7d7ebb9a30a691b306577f104` |
| `29_unlisted_string_fields.json` | `cf3f8bb076ba8b6a0c14a6e1d73b63f44f912a9b13eab16185370a39a3f09441` |
| `30_invalid_root_privilege.json` | `4e8c06938ed2a258d2120bcb18b357f2930a8d6e4f1c3be30dc9fa371d10f731` |
| `31_proposal_skips_checks.json` | `fef2fe460db05d241a966df4204ca99f4d377b0e9457091be1679d6729b91c10` |
| `32_corrupt_deny_post_digest.json` | `a1fbc2fcf2caf03a95911b7aab06130846eaecc950c1d9a3caaa425fcc15ab82` |
| `33_invalid_missing_block.json` | `090a22cbcb6efe641017b1c556d26d3cd16e5d2131086a30642042f8770c46a1` |
| `34_reversal_does_not_cascade.json` | `04ae217dfbe66a5edf997c52dd98be6dacf84bc6020191816940d3b858a3b5b4` |
| `35_invalid_no_event_id.json` | `79557cbc689a0658965504cb141dbb4d7df4645c5bda81727b22557ee0b89874` |
| `36_budget_used_exactly.json` | `b893c8aaaa912b39540455893504f215325f009536e0fdbf0ee7fa8b7ebf4ec9` |
| `37_refused_budget_exhausted.json` | `a979c343ed33e30f001e6e84d2c85c50765156818809c6466f7ec7e726f81d47` |
| `38_corrupt_permit_over_budget.json` | `421ec43057da7eee91e982da3047f356724e7e447db83d7503642d9bb032cb44` |
| `39_deny_and_propose_do_not_spend.json` | `81a99319f91a17515f93b46eb3c7a6ade9921b25e31b157009da584eab4de695` |
| `40_shrinking_never_capped.json` | `c4f3b02cac0ab9a64e1bbf619f0d83ae9c7ad62e77d9758f49b49e7516ec9ad4` |
| `41_refused_new_version_same_budget.json` | `c7bc3aa5ccd5b6be0aed9cc81ccfbde31afd434cb6d147fe0fce8babb0955516` |
| `42_refused_budget_zero.json` | `834c790664561732040cfae62e65231e1f8c7d24b0675b72b5b04ff32c87a6d0` |
| `43_refused_farmable_before_budget.json` | `254bf2ad4d4de006a735cdb4e0c0fb69cf6e7bc379f3f9c7a16c39c1cb4e3bb6` |
| `44_refused_budget_before_kind.json` | `1738ba5ba07f5136a86af5112d76dcc4778221fd95bd289a5b4c065f18e1e808` |
| `45_invalid_budget_value.json` | `4ca6f8c21eee25c13d472b687ca379990fdb7bc9c41aac18b3c8b7be0e29ec49` |
| `46_budgets_are_per_rule.json` | `d5c419a904e848f25f93a7c451bb982e2c7c8eadee762b01b45a9ed21b1efd2e` |
| `catalogue.json` | `8ec6f3afa6ecbf373138708031ca57fd27de4032a8e8e6bbc7d6a97a8a937ded` |
| `EXPECTED.json` | `1cb2f329cc1a46eeaf2a3b2436ba890ff8d9a53dd46d0815d7001a315e742b3d` |
