import { CivitaiDownloaderAPI } from "../../api/civitai.js";
export function setupEventListeners(ui) {
    // Modal close
    ui.closeButton.addEventListener('click', () => ui.closeModal());
    if (ui.fullscreenButton) {
        ui.fullscreenButton.addEventListener('click', () => ui.toggleFullscreen());
    }
    ui.modal.addEventListener('click', (event) => {
        if (event.target === ui.modal) ui.closeModal();
    });

    // Section switching. `closest` (not `matches`) so clicks that land on the
    // icon or label inside the button still switch tabs.
    ui.tabContainer.addEventListener('click', (event) => {
        const tabButton = event.target.closest('.civitai-downloader-tab');
        if (tabButton && ui.tabContainer.contains(tabButton)) {
            ui.switchTab(tabButton.dataset.tab);
        }
    });

    // Theme toggle (dark ⇄ light Claude palette)
    if (ui.themeToggleButton) {
        ui.themeToggleButton.addEventListener('click', () => ui.toggleTheme());
    }

    // Rail collapse (wide) / drawer open-close (narrow)
    if (ui.railCollapseButton) {
        ui.railCollapseButton.addEventListener('click', () => ui.toggleRail());
    }
    if (ui.railOpenButton) {
        ui.railOpenButton.addEventListener('click', (event) => {
            event.stopPropagation();
            ui.setRailOpen(!ui.modalContent?.classList.contains('rail-open'));
        });
    }
    if (ui.railScrim) {
        ui.railScrim.addEventListener('click', () => ui.setRailOpen(false));
    }

    // Esc closes the modal — but only when nothing is layered on top. Detail
    // panels, info panels and lightboxes each close themselves on Esc, so we
    // must not also tear down the whole window underneath them.
    document.addEventListener('keydown', (event) => {
        if (event.key !== 'Escape') return;
        if (!ui.modal?.classList.contains('open')) return;
        if (document.querySelector('.civitai-mymodel-detail-overlay, .civitai-browse-info-overlay, .civitai-lightbox')) return;
        if (ui.galleryLightbox && ui.galleryLightbox.style.display !== 'none') return;
        // A dialog handles Esc itself and stops propagation; this is the belt to
        // that braces, in case the key was pressed with focus outside the panel.
        if (ui.dialog?.isOpen) {
            ui.dialog.cancelTop();
            return;
        }
        ui.closeModal();
    });

    // --- FORMS ---
    ui.downloadForm.addEventListener('submit', (event) => {
        event.preventDefault();
        ui.handleDownloadSubmit();
    });

    // Change of model type should refresh subdir list
    ui.downloadModelTypeSelect.addEventListener('change', async () => {
        await ui.loadAndPopulateSubdirs(ui.downloadModelTypeSelect.value);
    });

    // Create new model type folder (first-level under models/)
    ui.createModelTypeButton.addEventListener('click', async () => {
        const name = await ui.showPrompt({
            title: 'New model type folder',
            message: 'Created as a first-level folder under models/.',
            placeholder: 'e.g. loras_experimental',
            confirmLabel: 'Create folder',
        });
        if (!name) return;
        try {
            const res = await CivitaiDownloaderAPI.createModelType(name);
            if (res && res.success) {
                await ui.populateModelTypes();
                ui.downloadModelTypeSelect.value = res.name;
                await ui.loadAndPopulateSubdirs(res.name);
                ui.showToast(`Created model type folder: ${res.name}`, 'success');
            } else {
                ui.showToast(res?.error || 'Failed to create model type folder', 'error');
            }
        } catch (e) {
            ui.showToast(e.details || e.message || 'Error creating model type folder', 'error');
        }
    });

    // Create new subfolder under current model type
    ui.createSubdirButton.addEventListener('click', async () => {
        const type = ui.downloadModelTypeSelect.value;
        const name = await ui.showPrompt({
            title: 'New subfolder',
            message: `Created under ${type}. Nested paths like A/B are allowed.`,
            placeholder: 'e.g. characters/anime',
            confirmLabel: 'Create folder',
        });
        if (!name) return;
        try {
            const res = await CivitaiDownloaderAPI.createModelDir(type, name);
            if (res && res.success) {
                await ui.loadAndPopulateSubdirs(type);
                if (ui.subdirSelect) ui.subdirSelect.value = res.created || '';
                ui.showToast(`Created folder: ${res.created}`, 'success');
            } else {
                ui.showToast(res?.error || 'Failed to create folder', 'error');
            }
        } catch (e) {
            ui.showToast(e.details || e.message || 'Error creating folder', 'error');
        }
    });

    ui.settingsForm.addEventListener('submit', (event) => {
        event.preventDefault();
        ui.handleSettingsSave();
    });

    // Download form inputs
    ui.modelUrlInput.addEventListener('input', () => ui.debounceFetchDownloadPreview());
    ui.modelUrlInput.addEventListener('paste', () => ui.debounceFetchDownloadPreview(0));
    ui.modelVersionIdInput.addEventListener('blur', () => ui.fetchAndDisplayDownloadPreview());

    // --- DYNAMIC CONTENT LISTENERS (Event Delegation) ---

    // Status tab actions (Cancel/Retry/Open/Clear) and click-to-toggle blur on thumbs
    ui.statusContent.addEventListener('click', async (event) => {
        const thumbContainer = event.target.closest('.civitai-thumbnail-container');
        if (thumbContainer) {
            const nsfwLevel = Number(thumbContainer.dataset.nsfwLevel ?? thumbContainer.getAttribute('data-nsfw-level'));
            const threshold = Number(ui.settings?.nsfwBlurMinLevel ?? 4);
            const enabled = ui.settings?.hideMatureInSearch === true;
            if (enabled && Number.isFinite(nsfwLevel) && nsfwLevel >= threshold) {
                if (thumbContainer.classList.contains('blurred')) {
                    thumbContainer.classList.remove('blurred');
                    const overlay = thumbContainer.querySelector('.civitai-nsfw-overlay');
                    if (overlay) overlay.remove();
                } else {
                    thumbContainer.classList.add('blurred');
                    if (!thumbContainer.querySelector('.civitai-nsfw-overlay')) {
                        const ov = document.createElement('div');
                        ov.className = 'civitai-nsfw-overlay';
                        ov.title = 'R-rated: click to reveal';
                        ov.textContent = 'R';
                        thumbContainer.appendChild(ov);
                    }
                }
                return; // consume
            }
        }

        const button = event.target.closest('button');
        if (!button) return;

        const downloadId = button.dataset.id;
        if (downloadId) {
            if (button.classList.contains('civitai-cancel-button')) ui.handleCancelDownload(downloadId);
            else if (button.classList.contains('civitai-retry-button')) ui.handleRetryDownload(downloadId, button);
            else if (button.classList.contains('civitai-openpath-button')) ui.handleOpenPath(downloadId, button);
        } else if (button.id === 'civitai-clear-history-button') {
            const ok = await ui.showConfirm({
                title: 'Clear history?',
                message: 'This removes every entry from the download history. It cannot be undone.',
                tone: 'warning',
                confirmLabel: 'Clear history',
            });
            if (ok) ui.handleClearHistory();
        }
    });

    // Download preview click-to-toggle blur
    ui.downloadPreviewArea.addEventListener('click', (event) => {
        const thumbContainer = event.target.closest('.civitai-thumbnail-container');
        if (thumbContainer) {
            const nsfwLevel = Number(thumbContainer.dataset.nsfwLevel ?? thumbContainer.getAttribute('data-nsfw-level'));
            const threshold = Number(ui.settings?.nsfwBlurMinLevel ?? 4);
            const enabled = ui.settings?.hideMatureInSearch === true;
            if (enabled && Number.isFinite(nsfwLevel) && nsfwLevel >= threshold) {
                if (thumbContainer.classList.contains('blurred')) {
                    thumbContainer.classList.remove('blurred');
                    const overlay = thumbContainer.querySelector('.civitai-nsfw-overlay');
                    if (overlay) overlay.remove();
                } else {
                    thumbContainer.classList.add('blurred');
                    if (!thumbContainer.querySelector('.civitai-nsfw-overlay')) {
                        const ov = document.createElement('div');
                        ov.className = 'civitai-nsfw-overlay';
                        ov.title = 'R-rated: click to reveal';
                        ov.textContent = 'R';
                        thumbContainer.appendChild(ov);
                    }
                }
            }
        }
    });


    if (ui.browseTypeSelect) {
        ui.browseTypeSelect.addEventListener('change', () => {
            const type = ui.browseTypeSelect.value;
            ui.browseActiveType = type;
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseSortSelect) {
        ui.browseSortSelect.addEventListener('change', () => {
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseLimitSelect) {
        ui.browseLimitSelect.addEventListener('change', () => {
            ui.browsePagination.limit = parseInt(ui.browseLimitSelect.value, 10) || 25;
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseSearchModeSelect) {
        const placeholders = { all: 'Search models...', name: 'Search by model name...', username: 'Search by username...' };
        ui.browseSearchModeSelect.addEventListener('change', () => {
            if (ui.browseSearchInput) {
                ui.browseSearchInput.placeholder = placeholders[ui.browseSearchModeSelect.value] || 'Search models...';
            }
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseSearchInput) {
        let _browseSearchDebounce = null;
        ui.browseSearchInput.addEventListener('input', () => {
            clearTimeout(_browseSearchDebounce);
            _browseSearchDebounce = setTimeout(() => {
                ui.browsePagination.currentPage = 1;
                ui.handleBrowseLoad();
            }, 500);
        });
    }

    if (ui.browseBaseModelPickerToggle) {
        ui.browseBaseModelPickerToggle.addEventListener('click', (event) => {
            event.stopPropagation();
            const dropdown = ui.browseBaseModelPickerDropdown;
            const isOpen = dropdown.style.display !== 'none';
            dropdown.style.display = isOpen ? 'none' : 'block';
        });
    }

    if (ui.browseBaseModelPickerSearch) {
        ui.browseBaseModelPickerSearch.addEventListener('input', () => {
            const q = ui.browseBaseModelPickerSearch.value.toLowerCase();
            ui.browseBaseModelPickerOptions.querySelectorAll('.civitai-base-model-option').forEach(label => {
                label.style.display = label.textContent.toLowerCase().includes(q) ? '' : 'none';
            });
        });
    }

    if (ui.browseBaseModelPickerOptions) {
        ui.browseBaseModelPickerOptions.addEventListener('change', () => {
            ui.updateBrowseBaseModelLabel();
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseBaseModelClearButton) {
        ui.browseBaseModelClearButton.addEventListener('click', () => {
            ui.browseBaseModelPickerOptions.querySelectorAll('input[type=checkbox]').forEach(cb => cb.checked = false);
            ui.updateBrowseBaseModelLabel();
            ui.browsePagination.currentPage = 1;
            ui.saveBrowseSettings();
            ui.handleBrowseLoad();
        });
    }

    // Close picker when clicking outside
    document.addEventListener('click', (event) => {
        if (ui.browseBaseModelPickerDropdown && ui.browseBaseModelPickerDropdown.style.display !== 'none') {
            if (!ui.browseBaseModelPickerDropdown.contains(event.target) && event.target !== ui.browseBaseModelPickerToggle) {
                ui.browseBaseModelPickerDropdown.style.display = 'none';
            }
        }
    });

    if (ui.browseRefreshButton) {
        ui.browseRefreshButton.addEventListener('click', () => {
            ui.handleBrowseLoad();
        });
    }

    if (ui.browseCardSizeSlider) {
        ui.browseCardSizeSlider.addEventListener('input', () => {
            const val = parseInt(ui.browseCardSizeSlider.value, 10);
            ui.modal.style.setProperty('--cfy-browse-card-min-w', `${val}px`);
            ui.saveBrowseSettings();
        });
    }

    if (ui.browsePaginationContainer) {
        ui.browsePaginationContainer.addEventListener('click', (event) => {
            const button = event.target.closest('.civitai-browse-page-button');
            if (button && !button.disabled) {
                const page = parseInt(button.dataset.page, 10);
                if (page && page !== ui.browsePagination.currentPage) {
                    ui.browsePagination.currentPage = page;
                    ui.handleBrowseLoad();
                    // Scroll browse tab content to top
                    ui.tabContents['browse']?.scrollTo({ top: 0, behavior: 'smooth' });
                }
            }
        });
    }

    // Browse results: download button + show all versions + nsfw toggle
    if (ui.browseResultsContainer) {
        ui.browseResultsContainer.addEventListener('click', (event) => {
            // Handle NSFW click-to-reveal for both legacy .civitai-thumbnail-container and new .civitai-browse-card-preview
            // The action overlay sits inside the preview, so its buttons must not
            // count as clicks on the artwork.
            const thumbContainer = !event.target.closest('.civitai-browse-card-overlay')
                && event.target.closest('.civitai-thumbnail-container, .civitai-browse-card-preview');
            if (thumbContainer) {
                const nsfwLevel = Number(thumbContainer.dataset.nsfwLevel ?? thumbContainer.getAttribute('data-nsfw-level'));
                const threshold = Number(ui.settings?.nsfwBlurMinLevel ?? 4);
                const enabled = ui.settings?.hideMatureInSearch === true;
                const blurred = thumbContainer.classList.contains('blurred');
                // On touch, a tap on revealed artwork opens the actions below
                // instead of blurring it again.
                if (enabled && Number.isFinite(nsfwLevel) && nsfwLevel >= threshold
                    && (blurred || !window.matchMedia('(hover: none)').matches)) {
                    if (blurred) {
                        thumbContainer.classList.remove('blurred');
                        const overlay = thumbContainer.querySelector('.civitai-nsfw-overlay');
                        if (overlay) overlay.remove();
                    } else {
                        thumbContainer.classList.add('blurred');
                        if (!thumbContainer.querySelector('.civitai-nsfw-overlay')) {
                            const ov = document.createElement('div');
                            ov.className = 'civitai-nsfw-overlay';
                            ov.title = 'R-rated: click to reveal';
                            ov.textContent = 'R';
                            thumbContainer.appendChild(ov);
                        }
                    }
                    return;
                }
            }

            // Touch devices have no hover, so the action overlay would otherwise
            // have to sit open permanently and hide every thumbnail. Tapping the
            // artwork opens it for that card only; tapping again closes it.
            const preview = event.target.closest('.civitai-browse-card-preview');
            if (preview && !event.target.closest('.civitai-browse-card-overlay')
                && window.matchMedia('(hover: none)').matches) {
                const card = preview.closest('.civitai-browse-card');
                if (card) {
                    const wasOpen = card.classList.contains('actions-open');
                    ui.browseResultsContainer.querySelectorAll('.civitai-browse-card.actions-open')
                        .forEach(c => c.classList.remove('actions-open'));
                    if (!wasOpen) card.classList.add('actions-open');
                    return;
                }
            }

            const infoButton = event.target.closest('.civitai-browse-card-info-btn');
            if (infoButton) {
                event.stopPropagation();
                ui.showBrowseCardInfo(infoButton.dataset.modelId);
                return;
            }

            const downloadButton = event.target.closest('.civitai-search-download-button');
            if (downloadButton) {
                event.preventDefault();
                const { modelId, versionId, modelType, baseModel, modelName, versionName } = downloadButton.dataset;
                if (!modelId || !versionId) { ui.showToast("Error: Missing data for download.", "error"); return; }
                const modelTypeInternalKey = ui.inferFolderFromCivitaiType(modelType, baseModel) || ui.settings.defaultModelType;
                ui.modelUrlInput.value = modelId;
                ui.modelVersionIdInput.value = versionId;
                ui.customFilenameInput.value = '';
                ui.forceRedownloadCheckbox.checked = false;
                ui.downloadModelTypeSelect.value = modelTypeInternalKey;
                // Setting .value fires no change event; the old type's subfolders must go.
                ui.subdirSelect.value = '';
                ui.loadAndPopulateSubdirs(modelTypeInternalKey);

                // Update "Selected" bar in Browse tab
                if (ui.browseSelectedBar && ui.browseSelectedText) {
                    const displayName = modelName || `Model #${modelId}`;
                    const displayVersion = versionName || `Version #${versionId}`;
                    ui.browseSelectedText.textContent = `${displayName}  —  ${displayVersion}`;
                    ui.browseSelectedBar.style.display = 'flex';
                }

                ui.switchTab('download');
                ui.showToast(`Filled download form for Model ID ${modelId}.`, 'info', 4000);
                ui.fetchAndDisplayDownloadPreview();
                return;
            }

            // The card overlay only lists the first three versions. The rest live
            // in the info modal, which lists every version with its size.
            const viewAllButton = event.target.closest('.show-all-versions-button');
            if (viewAllButton) {
                event.stopPropagation();
                ui.showBrowseCardInfo(viewAllButton.dataset.modelId);
            }
        });
    }

    // --- My Models Tab ---
    if (ui.myModelsLimitSelect) {
        ui.myModelsLimitSelect.addEventListener('change', () => {
            ui.myModelsPagination.limit = parseInt(ui.myModelsLimitSelect.value, 10) || 50;
            ui.myModelsPagination.currentPage = 1;
            ui.saveMyModelsSettings();
            ui.renderMyModels();
        });
    }

    if (ui.myModelsRefreshButton) {
        ui.myModelsRefreshButton.addEventListener('click', () => {
            ui._myModelsLoaded = true;
            ui.handleMyModelsLoad();
        });
    }

    if (ui.myModelsCardSizeSlider) {
        ui.myModelsCardSizeSlider.addEventListener('input', () => {
            const val = parseInt(ui.myModelsCardSizeSlider.value, 10);
            ui.modal.style.setProperty('--cfy-mymodels-card-min-w', `${val}px`);
            ui.saveMyModelsSettings();
        });
    }

    if (ui.myModelsTypeFilter) {
        ui.myModelsTypeFilter.addEventListener('change', () => {
            ui._myModelsLoaded = true;
            ui.saveMyModelsSettings();
            ui.handleMyModelsLoad();
        });
    }

    if (ui.myModelsBaseModelPickerToggle) {
        ui.myModelsBaseModelPickerToggle.addEventListener('click', (event) => {
            event.stopPropagation();
            const dropdown = ui.myModelsBaseModelPickerDropdown;
            if (dropdown) dropdown.style.display = (dropdown.style.display !== 'none') ? 'none' : 'block';
        });
    }

    if (ui.myModelsBaseModelPickerSearch) {
        ui.myModelsBaseModelPickerSearch.addEventListener('input', () => {
            const q = ui.myModelsBaseModelPickerSearch.value.toLowerCase();
            ui.myModelsBaseModelPickerOptions.querySelectorAll('.civitai-base-model-option').forEach(label => {
                label.style.display = label.textContent.toLowerCase().includes(q) ? '' : 'none';
            });
        });
    }

    if (ui.myModelsBaseModelPickerOptions) {
        ui.myModelsBaseModelPickerOptions.addEventListener('change', () => {
            ui.updateMyModelsBaseModelLabel();
            if (ui.myModelsPagination) ui.myModelsPagination.currentPage = 1;
            ui.saveMyModelsSettings();
            ui.renderMyModels();
        });
    }

    if (ui.myModelsBaseModelClearButton) {
        ui.myModelsBaseModelClearButton.addEventListener('click', () => {
            ui.myModelsBaseModelPickerOptions.querySelectorAll('input[type=checkbox]').forEach(cb => cb.checked = false);
            ui.updateMyModelsBaseModelLabel();
            if (ui.myModelsPagination) ui.myModelsPagination.currentPage = 1;
            ui.saveMyModelsSettings();
            ui.renderMyModels();
        });
    }

    // Close My Models base-model picker when clicking outside
    document.addEventListener('click', (event) => {
        const dd = ui.myModelsBaseModelPickerDropdown;
        if (dd && dd.style.display !== 'none') {
            if (!dd.contains(event.target) && event.target !== ui.myModelsBaseModelPickerToggle) {
                dd.style.display = 'none';
            }
        }
    });

    if (ui.myModelsSearchInput) {
        let _myModelsSearchDebounce = null;
        ui.myModelsSearchInput.addEventListener('input', () => {
            clearTimeout(_myModelsSearchDebounce);
            _myModelsSearchDebounce = setTimeout(() => {
                if (ui.myModelsPagination) ui.myModelsPagination.currentPage = 1;
                ui.renderMyModels();
            }, 200);
        });
    }

    if (ui.myModelsSortSelect) {
        ui.myModelsSortSelect.addEventListener('change', () => {
            if (ui.myModelsPagination) ui.myModelsPagination.currentPage = 1;
            ui.saveMyModelsSettings();
            ui.renderMyModels();
        });
    }

    if (ui.myModelsListContainer) {
        ui.myModelsListContainer.addEventListener('click', (event) => {
            const civitBtn = event.target.closest('.civitai-mymodel-opencivit-btn');
            if (civitBtn) {
                ui.handleMyModelOpenOnCivit(civitBtn.dataset.modelId);
                return;
            }
            const detailBtn = event.target.closest('.civitai-mymodel-detail-btn');
            if (detailBtn) {
                ui.handleMyModelViewDetail(detailBtn.dataset.relPath);
                return;
            }
            const deleteBtn = event.target.closest('.civitai-mymodel-delete-btn');
            if (deleteBtn) {
                ui.handleMyModelDelete(deleteBtn.dataset.relPath, deleteBtn.dataset.name, deleteBtn);
            }
        });
    }

    // --- Settings: Directory Settings ---
    if (ui.dirSaveBtn) {
        ui.dirSaveBtn.addEventListener('click', () => ui.saveDirectorySettings());
    }
    if (ui.dirRefreshBtn) {
        ui.dirRefreshBtn.addEventListener('click', () => ui.loadDirectorySettings(true));
    }

    // --- Settings: Model Maintenance ---
    if (ui.refreshModelInfoBtn) {
        ui.refreshModelInfoBtn.addEventListener('click', () => ui.handleRefreshModelInfo());
    }
    if (ui.updateThumbnailsBtn) {
        ui.updateThumbnailsBtn.addEventListener('click', () => ui.handleUpdateThumbnails());
    }
    if (ui.maintenanceStopBtn) {
        ui.maintenanceStopBtn.addEventListener('click', async () => {
            try { await CivitaiDownloaderAPI.maintenanceStop(); } catch (e) { /* ignore */ }
        });
    }
    if (ui.maintenanceSkipBtn) {
        ui.maintenanceSkipBtn.addEventListener('click', async () => {
            try { await CivitaiDownloaderAPI.maintenanceSkip(); } catch (e) { /* ignore */ }
        });
    }

    // --- Gallery Tab ---
    if (ui.galleryRefreshButton) {
        ui.galleryRefreshButton.addEventListener('click', () => {
            ui._galleryForceRefresh = true;
            ui.handleGalleryLoad();
        });
    }

    if (ui.gallerySubfolderSelect) {
        ui.gallerySubfolderSelect.addEventListener('change', () => {
            ui._galleryPage = 1;
            ui.saveGallerySettings();
            ui.handleGalleryLoad();
        });
    }

    if (ui.gallerySortSelect) {
        ui.gallerySortSelect.addEventListener('change', () => {
            ui._galleryPage = 1;
            ui.saveGallerySettings();
            ui.handleGalleryLoad();
        });
    }

    if (ui.galleryLimitSelect) {
        ui.galleryLimitSelect.addEventListener('change', () => {
            ui._galleryPage = 1;
            ui.saveGallerySettings();
            ui.handleGalleryLoad();
        });
    }

    if (ui.galleryCardSizeSlider) {
        ui.galleryCardSizeSlider.addEventListener('input', () => {
            const val = parseInt(ui.galleryCardSizeSlider.value, 10);
            if (ui.galleryGrid) ui.galleryGrid.style.setProperty('--cfy-gallery-card-w', `${val}px`);
            ui.saveGallerySettings();
        });
    }

    // Gallery grid click → handled by per-card listeners built in galleryHandler.js
    // (Grid-level listener kept only as fallback — card-level listeners take priority)

    // Lightbox controls
    if (ui.galleryLightboxClose) {
        ui.galleryLightboxClose.addEventListener('click', () => ui.closeGalleryLightbox());
    }
    if (ui.galleryLightboxPrev) {
        ui.galleryLightboxPrev.addEventListener('click', () => ui.lightboxPrev());
    }
    if (ui.galleryLightboxNext) {
        ui.galleryLightboxNext.addEventListener('click', () => ui.lightboxNext());
    }
    if (ui.galleryLightboxDownload) {
        ui.galleryLightboxDownload.addEventListener('click', (event) => {
            event.stopPropagation();
            ui.downloadCurrentLightboxImage();
        });
    }
    if (ui.galleryLightboxDelete) {
        ui.galleryLightboxDelete.addEventListener('click', (event) => {
            event.stopPropagation();
            ui.deleteCurrentLightboxImage();
        });
    }
    if (ui.galleryLightbox) {
        // Close on backdrop click
        ui.galleryLightbox.addEventListener('click', (event) => {
            if (event.target.classList.contains('civitai-gallery-lightbox-backdrop')) {
                ui.closeGalleryLightbox();
            }
        });
    }

    // Multi-select action bar
    if (ui.gallerySelectAllBtn) {
        ui.gallerySelectAllBtn.addEventListener('click', () => {
            if (!ui._galleryImages) return;
            ui._gallerySelected = new Set();
            ui._galleryImages.forEach(img => {
                ui._gallerySelected.add(`${img.filename}|||${img.subfolder ?? ''}`);
            });
            // Sync card DOM
            if (ui.galleryGrid) {
                ui.galleryGrid.querySelectorAll('.civitai-gallery-card').forEach(card => {
                    card.classList.add('selected');
                    const cb = card.querySelector('.civitai-gallery-card-checkbox');
                    if (cb) cb.innerHTML = '<i class="fas fa-check"></i>';
                });
            }
            ui.updateGallerySelectionBar();
        });
    }

    if (ui.galleryDeselectAllBtn) {
        ui.galleryDeselectAllBtn.addEventListener('click', () => {
            if (ui._gallerySelected) ui._gallerySelected.clear();
            if (ui.galleryGrid) {
                ui.galleryGrid.querySelectorAll('.civitai-gallery-card').forEach(card => {
                    card.classList.remove('selected');
                    const cb = card.querySelector('.civitai-gallery-card-checkbox');
                    if (cb) cb.innerHTML = '';
                });
            }
            ui.updateGallerySelectionBar();
        });
    }

    if (ui.galleryDownloadSelectedBtn) {
        ui.galleryDownloadSelectedBtn.addEventListener('click', () => ui.downloadSelectedGallery());
    }

    if (ui.galleryPostSelectedBtn) {
        ui.galleryPostSelectedBtn.addEventListener('click', () => ui.postSelectedGallery());
    }

    if (ui.galleryDeleteSelectedBtn) {
        ui.galleryDeleteSelectedBtn.addEventListener('click', () => ui.deleteSelectedGallery());
    }

    // Keyboard navigation for lightbox
    document.addEventListener('keydown', (event) => {
        if (!ui.galleryLightbox || ui.galleryLightbox.style.display === 'none') return;
        // The delete confirmation opens on top of the lightbox. Its own handler
        // swallows Esc and Enter, but not the arrows — without this the image
        // behind the dialog would change while the user is answering it.
        if (ui.dialog?.isOpen) return;
        if (event.key === 'ArrowLeft')  { ui.lightboxPrev(); event.preventDefault(); }
        if (event.key === 'ArrowRight') { ui.lightboxNext(); event.preventDefault(); }
        if (event.key === 'Escape')     { ui.closeGalleryLightbox(); event.preventDefault(); }
    });
}
