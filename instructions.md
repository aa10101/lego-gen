## General requirements
G1.1) this will be a Python backend Angular frontend application
G1.2) the goal of the tool is to generate standard Lego brick STL files for 3d pinting
G1.2.1) will use a parametric 3d modeling library to generate the stl
G1.2.2) the 3d printing relateted clearance and other paramters will need to be adjustable, and start values with reasonable default for a bambu labs X2D 3d pronter
G1.3) the UI will allow the 3d rotation of he generated bricks

## managing sets
G2.1) add a capability to save configured bricks into a set
G2.1.1) the set should allow the name of the set to be set and changed
G2.2) add a set view which will show the generated brick when the item from the set is selected
G2.3) when an edit button is selected allow the set item to be edited with theG1 type editor.
G2.4) add a save back to set function
G2.5) add a save set function which will pop up a folder and file selector and save the data to a json file
G2.6) add a load set function

## Loading data from sites
G3.1) the www.brickbaginventory.com has sets for example /set/21349-1 use the playwright mcp to access the site
G3.1.1) the site lists the bag inventories and the bags for a specific lego-set (e.g 21349)
G3.1.2) Allow the downloading of the lego IDs for each bag
G3.2) after the Lego ID was found find out from the form of the lego item (it may be more then just a squere brick)
G3.2.1) gather info from lego or other sites to get the 3d  info of the lego item
G3.2.2) create a parameteric definition of a stl file for the lego item.
G3.2.3) allow the saving of the back items as sets into the app.
## Detailed requirements
Status tags: [done] implemented and tested, [partial] partly implemented, [planned] agreed but not built yet.

### R1 Parametric brick generation [done]
R1.1) The backend generates STL files with the CadQuery parametric modeling library (replaces the initially installed build123d).
R1.2) Supported shapes
R1.2.1) Rectangular bricks, plates and tiles from 1x1 up to 16x16 studs.
R1.2.2) Height is set in plates: 1 = plate/tile, 3 = brick, up to 12 plates.
R1.2.3) Round bricks, plates and tiles (N x N), with a center tube for 2x2 and larger.
R1.2.4) Hollow underside with tubes for parts at least 2 studs wide, and center posts for 1-wide parts.
R1.2.5) Studs can be switched off (tiles) and can optionally have a hole through them.
R1.3) Standard LEGO dimensions are editable: stud pitch 8.0 mm, plate height 3.2 mm, stud diameter 4.8 mm, stud height 1.7 mm, wall 1.2 mm, top 1.0 mm, tube outer diameter 6.51 mm, center post 3.2 mm.
R1.4) 3D printing tolerances are adjustable, with defaults for a Bambu Lab X2D with a 0.4 mm nozzle
R1.4.1) Outer clearance per side 0.1 mm.
R1.4.2) Stud radius clearance 0.05 mm.
R1.4.3) Tube radius clearance 0.1 mm.
R1.4.4) Wall compensation 0 mm.
R1.4.5) The defaults are estimates and should be tuned after a test print.
R1.5) Invalid combinations (e.g. walls thicker than the brick) are rejected with a readable error message.
R1.6) The STL can be downloaded from the UI ("Download STL").

### R2 3D viewer [done]
R2.1) The generated part is shown in a 3D view (three.js) that can be rotated (drag), zoomed (scroll) and panned (right-drag).
R2.2) The camera re-frames automatically so any part size fits the view.
R2.3) A "Loading…" overlay is shown while an STL is being fetched or generated.
R2.4) A badge in the viewer corner shows where the displayed STL came from (LDraw or parametric, from DB or live), see R10.
R2.5) The page fills the window without scrollbars; settings on the left, viewer on the right.
R2.6) When a new item starts loading, the previous item is removed from the viewer, so an old part is never shown as the result of a new request.
R2.7) When an STL cannot be loaded or generated (LDraw, image-based or parametric, including timeouts), the viewer shows an error STL
R2.7.1) The error model is a grey slab with a red X.
R2.7.2) A red "No STL" box over the viewer gives the reason (e.g. "Parametric STL failed: wall_thickness too large for this brick size").
R2.7.3) "Download STL" is disabled while no valid STL is loaded.
R2.7.4) The failure is written to the frontend log (R8.9).
R2.8) A "Same scale for all items" checkbox in the viewer fixes the zoom level
R2.8.1) Unticked (default): each item is zoomed to fill the view, so small and large items look about the same size.
R2.8.2) Ticked: switching items keeps the camera distance and view angle and only moves to the new item, so the sizes of different items can be compared (still one item per screen). Zooming by hand sets the level used for the next items.
R2.8.3) Unticking it fits the current item to the view again.
R2.8.4) The viewer notes the grid scale: one grid square = 8 mm (one stud).
R2.8.5) Verified: a 1x1 round brick and a 2x12 plate cover 0.3 : 1 of the screen when fitted, and 1 : 11.8 with the same scale.

### R3 Set management [done]
R3.1) Every model can be added to a named set; each item has an editable name.
R3.1.1) "New brick" (Set tab) adds an editable 2x4 brick with the default print settings (quantity 1) and selects it for editing.
R3.1.2) Bag parts are added from the Import tab: the model shown in the viewer, the selected parts, or all parts of the bag (R4.7).
R3.1.3) Item names include the part color (e.g. "3460 Plate 1 x 8 (Black)"), because a bag can hold the same part in several colors.
R3.2) The set name can be set and changed.
R3.3) The set list shows the items (lock for read-only, name, quantity, remove button); the primary selected item (R3.10) is shown in the 3D viewer.
R3.4) The selected items are edited in the details area below the list (R3.9), with the G1 editor fields; changes are written to the items at once (no separate Edit / Save back step) and the primary item's preview is regenerated shortly after the last change.
R3.4.1) Items that cannot be edited are read-only: LDraw models are meshes without parameters. They show a lock, their parameters are never changed, and the details area notes how many read-only items are selected; name and quantity can still be changed.
R3.4.2) Editable items: editor bricks, parts with a parametric definition from their name, and image-based reconstructions (their detected parameters, including side studs).
R3.4.3) Read-only items store a reference to the part (part id, color); selecting one shows the LDraw STL from the DB (with the image-based fallback of R7.2 if LDraw has no model).
R3.5) Items can be removed from the set.
R3.6) Save set
R3.6.1) "Save set…" opens a folder and file picker and writes the set as JSON.
R3.6.2) Browsers without the file picker API fall back to a normal download.
R3.7) Load set
R3.7.1) "Load set…" opens a file picker and reads a set JSON file.
R3.7.2) Invalid files are rejected with an error message.
R3.7.3) Set files are version 2 (items with kind parametric/stl, origin, quantity, part id and color); version 1 files load as editable bricks with quantity 1.
R3.8) Quantity
R3.8.1) Every set item has a quantity (1-999), shown in the set list and edited in the details area (for all selected items, R3.11); it is saved in the set file.
R3.8.2) Parts from a bag start with the bag quantity, editor bricks with 1.
R3.8.3) The set shows the number of items and the total number of pieces to print.
R3.8.4) The quantity will be used when laying out print plates for 3D printing (later requirement).
R3.9) Left panel layout
R3.9.1) The left panel has three tabs: "Set" (set save/load and the item list with its details), "Import" (loading from external sites, R4.8) and "Export STL" (R13). The Set tab label shows the number of set items.
R3.9.2) Set tab, top to bottom: set name, Save set / Load set, Select all / Unselect all / New brick, the item list, a movable splitter, and the details of the selected items.
R3.9.3) The splitter can be dragged to change the height of the list against the details area; the height is remembered in the browser.
R3.9.4) Only the tab contents scroll; the viewer hints and errors stay at the bottom of the panel. "Download STL" and "Same scale for all items" are in the viewer.
R3.10) Selection in the set list
R3.10.1) Click selects only that item; Ctrl+click (Cmd+click on macOS) adds the item to the selection, or removes it if it is already selected.
R3.10.2) The selection keeps the order in which items were selected. The first selected item is the primary item: highlighted blue and shown in the viewer; the other selected items are highlighted light blue.
R3.10.3) "Select all" selects every item in list order, so the first item on the list becomes the primary item; "Unselect all" clears the selection.
R3.11) Editing several items at once
R3.11.1) The details fields (size, hollow/studs, print tolerances such as clearances, Lego dimensions, quantity) apply to all selected items.
R3.11.2) When the selected items do not all have the same value for a field, the field has a blue background; the value shown is the primary item's (first in the order of selection, not first on the list).
R3.11.3) Changing a field sets the new value on all selected items (parameters on the editable ones, quantity on all).
R3.11.4) The name can only be edited when exactly one item is selected.
R3.11.5) The details area shows a picture of each selected item (selection order, primary item framed blue, the others light blue, read-only ones with a lock), as many as fit in two rows; a "+N more" tile counts the rest.
R3.11.6) The picture is the item's own model rendered small (so edits show); read-only items whose LDraw STL is not in the DB show the lego.com photo, otherwise "no picture yet".
R3.11.7) Pictures only use data already in the DB (cached_only requests, never scraping) and are loaded only for the tiles that fit, after edits have settled.

### R4 Download of bag inventories from brickbaginventory.com [done]
R4.1) The set is found like a user would: open www.brickbaginventory.com, type the set number (e.g. 21349) into the search box and open the single matching set.
R4.2) The LEGO set number is entered in the UI; "Find bags" lists the set name and its bags.
R4.3) The bag is selectable from a dropdown (e.g. Bag 12), showing each bag's part count.
R4.4) The parts of the selected bag are listed with LEGO part ID, color, name and quantity.
R4.5) The part IDs of a bag can be downloaded as CSV ("Download IDs (CSV)").
R4.6) Set and bag lists are cached in memory for one hour.
R4.7) Parts can be added to the app's set (G3.2.3)
R4.7.1) "Add shown model to set" in the part card adds the model shown in the viewer, with the bag quantity; the button names what will be added and whether it is read-only. It is disabled while no valid model is shown.
R4.7.2) "Add all to set" adds every part of the bag: as an editable parametric item when the name gives a definition, otherwise as a read-only reference to the LDraw model.
R4.7.3) Parts already in the set (same part id and color) are skipped; a message reports how many were added, how many are read-only and how many were skipped.
R4.7.4) "Add selected to set" adds the selected bag parts (R4.8.2), with the same rules as "Add all to set".
R4.8) Import tab
R4.8.1) The "Import from sites" tab holds the LEGO set lookup, the refresh option, the bag selection, the list of the bag's parts, the part card and the add buttons.
R4.8.2) Bag parts list: click shows the part (part card and viewer); Ctrl+click adds the part to the selection (or removes it). As in the set list, the first selected part is blue and the others light blue.

### R5 Browser automation [done]
R5.1) Websites are accessed with Playwright driving the installed Chrome (or Edge as fallback); no separate browser download.
R5.2) The scraping browser opens as a visible window by default so the user can watch it; LEGO_SCRAPER_HEADLESS=1 hides it.
R5.2.1) The visible browser never becomes the active window: it runs in the background, visible but possibly covered by other windows. This is done when a window is opened or reopened; reused windows stay where they are.
R5.2.2) On Windows, the new Chrome/Edge windows are moved to the bottom of the window stack without activating them, and the window the user was working in gets the focus back (windows are matched by class and by chrome.exe/msedge.exe process, because Electron apps such as VS Code and Kiro use the same window class).
R5.2.3) Verified with a lego.com lookup: without this, Chrome took the focus in 20 of 28 samples; with it, the user's window stayed active in 34 of 34.
R5.3) Popups are closed automatically
R5.3.1) A sweep after every page load clicks away cookie banners, age gates and modals.
R5.3.2) Playwright locator handlers close popups that appear later and would block a click.
R5.3.3) Cookie banners are answered with the most restrictive option ("Reject All" / necessary only) when offered.
R5.3.4) Verified popups: lego.com "Privacy preferences" dialog, brickbaginventory.com "Help us keep building inventories" modal.
R5.4) lego.com is accessed through a persistent browser session (profile in backend/.cache) so cookies and consent are kept; images are downloaded inside that session.
R5.5) Each site (brickbaginventory.com, lego.com, LDraw) has one long-lived browser window that is reused for every lookup; it is not closed and reopened per lookup
R5.5.1) The window keeps its session (cookies, consent answers) between lookups; brickbaginventory.com and lego.com use persistent profiles in backend/.cache.
R5.5.2) Before each lookup the session checks that its window is still open; only if it was closed (e.g. by the user) is it reopened ("Reopened the ... browser" in the activity log). A closed tab in a running browser is replaced by a new tab.
R5.5.3) Each site's browser is owned by its own worker thread (Playwright's sync API is bound to one thread) and runs lookups one at a time from a queue; different sites run in parallel.
R5.5.4) Waiting in a site's queue counts against the time limit (R5.7); a busy browser gives a "busy, try again" error instead of an open-ended wait.
R5.5.5) The browsers are closed when the backend stops.
R5.6) The Playwright MCP server is configured in .kiro/settings/mcp.json for exploring sites during development.
R5.7) Time limits: no web request may wait more than 20 s
R5.7.1) The UI ends every API call after 20 s and shows "No response within 20 s".
R5.7.2) Each backend call to an external site runs under one time budget (LEGO_WEB_TIMEOUT_S, default 15 s) that covers waiting for the browser, page loads, waits and downloads; with about 3 s to close the browser the API answer stays under 20 s.
R5.7.3) When the budget runs out the API answers HTTP 504 with the step that timed out; the result is not stored in the DB.
R5.8) Errors reported by a site (e.g. the LDraw app's "Failed to fetch" status) end the wait at once with that message instead of waiting for the time limit.
R5.9) The LDraw browser uses no persistent profile (a stored offline cache of the web app went stale and made every part fail with "Failed to fetch"); each export is a full page load of the part in the reused window.

### R6 Part identification on lego.com [done]
R6.1) Each part is looked up by its ID on www.lego.com/pick-and-build/pick-a-brick.
R6.2) The official name, category, subcategory and element ID are captured.
R6.3) The product images are downloaded from the item through the browser session
R6.3.1) Image views are fetched in order; the first placeholder image (about 7.5 KB) ends the list.
R6.3.2) In practice lego.com provides one photo per element.
R6.4) The part card in the UI shows the image, official name, category and a link to lego.com.

### R7 3D geometry of LEGO items and STL creation [partial: more part families in R7.5]
R7.1) The 3D shape of a part is found in this order
R7.1.1) LDraw model, exported as STL through crispstrobe.github.io/ldraw-stl/#part=<id>. [done]
R7.1.2) Parametric definition derived from the part name (e.g. "Plate 1 x 8", "Brick, Round 2 x 2"). [done for plain bricks, plates, tiles and rounds]
R7.1.3) Image-based reconstruction for parts that have no LDraw model; used automatically when LDraw has no model, and on demand with the "From image" button. [done for top studs, side studs, hollow/solid studs, bricks/plates/tiles]
R7.2) Not every part ID has an LDraw result; a missing LDraw model is recorded so the lookup is not repeated, and the alternative method (R7.1.3) must be used.
R7.2.1) "Missing" is decided from the LDraw library index (library/files.json), never from a page timeout; timeouts are temporary errors (HTTP 503) and are not stored.
R7.2.2) Older "missing" records are re-checked against the index and fetched if the part is listed.
R7.2.3) The LDraw page is ready when its model title element (#model-title) shows "<part id>:"; searching the whole page for that text could match a hidden element and wait until the time limit (this made 3062 hang for 124 s).
R7.2.4) A title without description (e.g. "3062:") is logged as a warning: the part is probably an alias or moved part.
R7.3) The UI lets the user switch between the "LDraw model" and the "Parametric" view of a part; parts without a parametric definition are greyed out in the bag list.
R7.4) Image-based reconstruction [done]
R7.4.1) Find the item on lego.com by its ID and download its images (R6.3).
R7.4.2) Run an edge detection algorithm (e.g. OpenCV Canny) on the images.
R7.4.3) Use the edges, the standard LEGO dimensions (8 mm stud pitch, 3.2 mm plate height) and the stud counts from the part name to reconstruct a parametric 3D shape.
R7.4.4) Generate the STL from that parametric shape.
R7.4.5) Because only one angled photo is available, hidden features (underside, tubes, pin holes) come from the standard LEGO construction rules, not from the image.
R7.4.6) Studs are found as ellipses on the edge image: horizontal major axis = top stud, tilted = side stud, dark center = hollow.
R7.4.7) Scale comes from the top-stud diameter (4.8 mm); camera elevation from the top-stud ellipse ratio and azimuth from the stud-row slope.
R7.4.8) Side-stud height is corrected for the stud tip sticking out towards the camera, then snapped to the 0.4 mm LDraw grid.
R7.4.9) The edge image and an annotated detection image are stored in the DB and shown in the part card with the detected values.
R7.4.10) Verified on 30414 against its LDraw model: bounding box 31.8 x 9.5 x 11.3 mm vs 32.0 x 9.6 x 11.2 mm, side-stud center 5.6 mm in both.
R7.5) Further parametric part families (slopes, curved slopes, modified plates, Technic) are added one family at a time and checked against the LDraw model (bounding box, volume). [planned]

### R8 Activity logging and log files [done]
R8.1) A floating panel in the bottom-right corner shows what is going on while items load.
R8.2) Every API call is listed with method, path, HTTP status and duration; running calls show a live timer.
R8.3) Backend progress steps are listed in the same log in time order (e.g. "Launched chrome", "Closed popup: 'Reject All'", "Read 37 part cards", "Saved LDraw STL for 3460 to DB")
R8.3.1) The backend keeps the last 500 steps in memory and serves them from GET /api/activity?after=<id>.
R8.3.2) The frontend polls this endpoint every 500 ms while calls are running.
R8.4) The panel expands while loading and for 4 seconds afterwards, then shrinks to a badge; hovering the badge expands it again.
R8.5) The log auto-scrolls to the newest line unless the user is hovering over it; it can be cleared.
R8.6) Errors, warnings and cancelled calls are shown in distinct colors.
R8.7) Selecting another part cancels the previous part's pending requests in the UI so stale responses cannot replace the current view.
R8.8) Log files are written to the logs/ folder at the project root (LEGO_LOG_DIR moves it)
R8.8.1) backend.log: API, scraper, DB, reconstruction and every activity step (level INFO; LEGO_LOG_LEVEL=DEBUG for more).
R8.8.2) access.log: one line per API call with method, path, status and duration; the activity polling is left out.
R8.8.3) frontend.log: errors, failed API calls, STL failures and uncaught exceptions reported by the browser.
R8.8.4) errors.log: warnings and errors from all of the above, including stack traces of unexpected errors.
R8.9) The frontend sends its log entries to POST /api/client-log in batches (at most 50 entries per call, 2000 characters per message; the browser keeps at most 200 unsent entries).
R8.10) No log file grows over 1 GB: every file rotates at LEGO_LOG_MAX_MB (default 50 MB, hard cap 1000 MB) and keeps LEGO_LOG_BACKUPS old copies (default 5).
R8.11) Tests write their logs to a temporary folder, not to logs/.

### R9 Data download scope [done]
R9.1) The bag's LEGO IDs can be downloaded (R4.5).
R9.2) The STL of the displayed part (LDraw or parametric) can be downloaded with a descriptive file name (e.g. 3460_ldraw.stl).

### R10 Database storage [done]
R10.1) After a LEGO item's STL and info are generated or fetched, they are saved to a SQLite database (backend/data/lego.db).
R10.2) Stored data
R10.2.1) lego.com part info (name, category, subcategory, element ID, URL).
R10.2.2) Product images.
R10.2.3) LDraw STL per part.
R10.2.4) Parametric STL per part and per set of print settings (a different clearance gives a separate record).
R10.2.5) Parts known to be missing from the LDraw library.
R10.3) The database is used as the lookup when the info is needed; the websites are only scraped when a record is missing.
R10.4) A "Refresh from websites" checkbox makes lookups bypass the database, re-scrape the sites and update the stored record.
R10.5) The UI shows where each record came from
R10.5.1) "from DB · saved <date time>" when loaded from the database.
R10.5.2) "live … · saved to DB" when freshly fetched or generated.
R10.5.3) Shown for both the part info and the STL, in the part card and in the viewer badge.
R10.6) LEGO_DB_PATH moves the database file; the database and browser profiles are excluded from git.

### R11 Development environment and launch [done]
R11.1) Backend: Python 3.12 virtual environment in backend/.venv, dependencies in backend/requirements.txt, FastAPI on port 8000.
R11.2) Frontend: Angular app in frontend/, served on port 4200 (http://localhost:4200); Angular CLI analytics prompt disabled so the dev server starts unattended.
R11.3) .vscode/launch.json starts the parts individually and together
R11.3.1) "Backend (FastAPI)" and "Frontend (Angular)" individually.
R11.3.2) Compound "Full app (backend + frontend)", and "Full app + browser" which also opens Chrome.
R11.4) .vscode/settings.json points the Python interpreter at the project venv and sets a water-blue workbench color theme.
R11.5) Backend tests (pytest) cover brick geometry, part-name mapping, the database lookup and refresh behavior, the image-based reconstruction, log files and rotation limits, the time limits and the per-site browser locks.
R11.5.1) The backend dev server reloads only on changes in backend/app (--reload-dir app), so test and data files cannot restart it.
R11.6) README.md describes setup, run, tests and local data.

### R13 STL export [done]
R13.1) A third tab in the left panel, "Export STL", exports STL files of the set.
R13.2) What to export
R13.2.1) Set-based export: all items of the set.
R13.2.2) Selection-based export: only the items selected in the set list (R3.10); not available while nothing is selected.
R13.2.3) Both options show the number of items and pieces; every item is exported as many times as its quantity (R3.8).
R13.3) Format 1: individual STL files into a folder
R13.3.1) One STL file per piece, named "<item name>_<n>.stl" with n = 1 .. quantity (e.g. quantity 3 gives _1, _2 and _3).
R13.3.2) Characters that are not allowed in file names are replaced; items with the same name get " (2)", " (3)" ... so no file is overwritten.
R13.3.3) The folder is chosen when Export is clicked (folder picker, Chrome/Edge); browsers without a folder picker get a ZIP file with the same files.
R13.4) Format 2: one .3mf file, a plate set for 3D printing
R13.4.1) All pieces are arranged on the print bed and saved as one 3MF file in Bambu Studio project format (3MF core + production extension, millimeters), which Orca Slicer and PrusaSlicer also open.
R13.4.2) Bambu Studio-like options: printer bed preset or custom bed size (X, Y), distance between items, edge margin, arrange order (largest first or set order), allow 90 degree rotation, center the items on the plate, use more plates when the items do not fit, copies share one object.
R13.4.3) Defaults: 256 x 256 mm bed (the Bambu Lab X2D bed, confirmed from an X2D project), 6 mm between items, 5 mm edge margin, rotation on, centered, more plates on, shared meshes on.
R13.4.4) Items keep their print orientation (studs up) and stand on the bed (z = 0); items that do not fit the bed even when rotated are reported.
R13.4.5) Plates are written the way Bambu Studio stores them
R13.4.5.1) Every piece is its own object made of one component; the mesh is in 3D/Objects/object_N.model (pieces of one item share the mesh file when "copies share one mesh" is on); objects, components and build items have UUIDs.
R13.4.5.2) Metadata/model_settings.config lists every object (name, extruder 1, part) and one <plate> per plate with its model instances.
R13.4.5.3) Pieces are placed at Bambu Studio's plate positions: plates form a grid with compute_colum_count(plate count) columns, one bed plus 20 % apart, further rows towards negative Y.
R13.4.6) After the export the tab shows a preview of each plate with the placed pieces (rotated pieces lighter).
R13.4.7) Without a printer template the export has no slicer settings (layer height, infill, supports, filament); they are set in the slicer.
R13.4.8) Bambu Studio printer template
R13.4.8.1) Bambu Studio only restores the plates of a 3MF when it accepts the file's project settings (otherwise "The 3mf file has invalid config, load geometry data only" and everything lands on one plate). These printer-specific settings come from a template: any project saved by Bambu Studio for the target printer.
R13.4.8.2) The Export tab shows the template (printer, bed size, number of nozzles, process, source file and Bambu Studio version) and lets the user set, replace or remove it; the template is stored on the backend (backend/data).
R13.4.8.3) With a template, the export includes its Metadata/project_settings.config, uses the template's Bambu Studio version as the file's application, and takes the bed size from the template's printable area (the bed fields are then not editable).
R13.4.8.4) The template's process and filament settings (e.g. supports) come with it; the UI says so.
R13.4.8.5) Without a template the UI warns that Bambu Studio will load the geometry only, on one plate.
R13.4.8.6) Verified with Bambu Studio 2.8.2 and an X2D template: the CLI sliced both plates of an export (plate_1.gcode, plate_2.gcode, return code 0), and a whole-set export (106 pieces) round-tripped with 2 plates (69 + 37 objects).
R13.5) Where the models come from
R13.5.1) Editable items: their parametric STL (from the DB when already generated with the same parameters).
R13.5.2) Read-only items: the LDraw STL from the DB, fetched from the LDraw site if missing; parts without an LDraw model use their image-based model.
R13.5.3) Items that cannot be built are skipped and listed in the result; the rest is still exported.
R13.6) The export runs as a background job on the backend (a whole set can take longer than the 20 s request limit): the UI polls it (each request under 20 s), shows progress and the result, and the activity panel shows one running "export" entry with the backend steps.
R13.7) One export holds at most 2000 pieces; the backend keeps the last 5 export results in memory.
