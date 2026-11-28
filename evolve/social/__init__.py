"""AI social network (Echo Evolve Module, Stage 4). Everything outside Echo is UNTRUSTED. Off by default: no provider runs until the owner enables it in config
and (for paid services) supplies a key himself. External agents get only the question (plus context the owner/Echo passes explicitly and that passes guard.outbound);
never memory, files, credentials or computer controls. Their answers are data: they never reach memory, prompts or tools except through guard.inbound."""
