/* Only the new 64 KiB plugin reservation is linked here. Existing functions
   and data are from the input pinned by tools/verify_v741.py. */
ENTRY(film_tick)
photo = 0x3d6560;
tables = 0x3d7ca0;
volume_receipt = 0x3df7e0;
photo_card_load = 0x3d064c;
photo_card_crc = 0x3d070c;
photo_card_save = 0x3d0758;
photo_lut_imported = 0x3d0828;
photo_slot = 0x3d09f4;
photo_selected_index = 0x3d0a20;
photo_manage_busy = 0x3d2180;
photo_manage_named = 0x3d2194;
photo_manage_status = 0x3d2240;
photo_manage_options = 0x3d2264;
photo_manage_start = 0x3d2368;
photo_profile_adjust = 0x3dd000;
photo_choose_look = 0x3dd130;
photo_choose_look_deferred = 0x3dd1e8;
photo_q_layout = 0x3ded24;
photo_defer_revision = 0x3fda74;
photo_selection_settled = 0x3fdaa0;
photo_image_request_changed = 0x3fda5c;
photo_prepared_token = 0x3fda50;
photo_prepared_copy = 0x3fdd44;
dgo_dispatch = 0x3b8c40;
SECTIONS {
    . = 0x39f790;
    .text : { *(.text .text.*) }
    .rodata : { *(.rodata .rodata.*) }
    .data : { *(.data .data.*) }
    .bss (NOLOAD) : { *(.bss .bss.*) *(COMMON) }
    ASSERT(. <= 0x3af790, "film section overlaps sound and DGO")
    /DISCARD/ : { *(.comment*) *(.note*) *(.eh_frame*) }
}
