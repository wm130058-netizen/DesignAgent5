(function () {
    var folder = job.folder;
    var status = File(folder + '/photoshop.txt');
    var lines = [];
    var doc = null;
    var source = null;
    var oldDialogs = app.displayDialogs;
    var oldRuler = app.preferences.rulerUnits;
    var oldType = app.preferences.typeUnits;
    var oldDocument = app.documents.length ? app.activeDocument : null;

    function file(name) { return File(folder + '/' + name); }
    function px(value) { return UnitValue(value, 'px'); }
    function png(document, name) {
        document.saveAs(file(name), new PNGSaveOptions(), true, Extension.LOWERCASE);
    }
    var fontCache = {};
    function resolveFont(preferred) {
        if (preferred && fontCache[preferred]) return fontCache[preferred];
        var candidates = [preferred, 'MicrosoftYaHei', 'MicrosoftYaHei-Bold', 'SimHei', 'KaiTi', 'SimSun', 'STHeiti'];
        for (var i = 0; i < candidates.length; i++) {
            if (!candidates[i]) continue;
            if (fontCache[candidates[i]]) {
                if (preferred) fontCache[preferred] = fontCache[candidates[i]];
                return fontCache[candidates[i]];
            }
            try {
                var f = app.fonts.getByName(candidates[i]);
                if (f) {
                    fontCache[candidates[i]] = f.postScriptName;
                    if (preferred) fontCache[preferred] = f.postScriptName;
                    return f.postScriptName;
                }
            } catch (e) {}
        }
        var fallback = app.fonts.length ? app.fonts[0].postScriptName : 'ArialMT';
        if (preferred) fontCache[preferred] = fallback;
        return fallback;
    }
    function findLayers(container, output) {
        for (var i = 0; i < container.layers.length; i++) {
            var layer = container.layers[i];
            if (layer.typename === 'LayerSet') findLayers(layer, output);
            else output.push(layer);
        }
        return output;
    }
    function getOrCreateGroup(document, groupName, cache) {
        if (cache[groupName]) return cache[groupName];
        var g = document.layerSets.add();
        g.name = groupName;
        cache[groupName] = g;
        return g;
    }

    try {
        app.displayDialogs = DialogModes.NO;
        app.preferences.rulerUnits = Units.PIXELS;
        app.preferences.typeUnits = TypeUnits.POINTS;

        doc = app.documents.add(
            job.width,
            job.height,
            job.dpi,
            'Design Agent 5.0',
            NewDocumentMode.RGB,
            DocumentFill.TRANSPARENT,
            1,
            BitsPerChannelType.EIGHT,
            'sRGB IEC61966-2.1'
        );
        var emptyLayer = doc.activeLayer;
        var visibleActive = null;
        var groupCache = {};

        for (var i = 0; i < job.layers.length; i++) {
            var spec = job.layers[i];
            var groupName = spec.group || '图层';
            var group = getOrCreateGroup(doc, groupName, groupCache);
            var layer;
            if (spec.type === 'text') {
                layer = group.artLayers.add();
                layer.kind = LayerKind.TEXT;
                var text = layer.textItem;
                text.font = resolveFont(spec.font || 'MicrosoftYaHei');
                text.contents = (spec.text || '').replace(/\r?\n/g, '\r');
                text.size = UnitValue((spec.size || 24) * 72 / job.dpi, 'pt');
                text.position = [px(spec.x || 0), px(spec.y || 40)];
                var ink = new SolidColor();
                ink.rgb.hexValue = (spec.color || '1D1D1F').replace('#', '');
                text.color = ink;
                if (spec.text_box) {
                    var box = spec.text_box;
                    var glyphs = layer.bounds;
                    var gw = Math.max(1, glyphs[2].as('px') - glyphs[0].as('px'));
                    var gh = Math.max(1, glyphs[3].as('px') - glyphs[1].as('px'));
                    var scale = Math.min(1, (box[2] - box[0]) / gw, (box[3] - box[1]) / gh);
                    if (scale < 1 && scale > 0.2) {
                        text.size = UnitValue((spec.size || 24) * scale * 72 / job.dpi, 'pt');
                    }
                    glyphs = layer.bounds;
                    var leftFix = Math.max(0, box[0] - glyphs[0].as('px')) - Math.max(0, glyphs[2].as('px') - box[2]);
                    var topFix = Math.max(0, box[1] - glyphs[1].as('px')) - Math.max(0, glyphs[3].as('px') - box[3]);
                    if (leftFix || topFix) layer.translate(px(leftFix), px(topFix));
                }
            } else {
                source = app.open(File(spec.file));
                try {
                    layer = source.activeLayer.duplicate(doc, ElementPlacement.PLACEATBEGINNING);
                } finally {
                    source.close(SaveOptions.DONOTSAVECHANGES);
                    source = null;
                }
                app.activeDocument = doc;
                layer.move(group, ElementPlacement.INSIDE);
                var bounds = layer.bounds;
                layer.translate(px((spec.x || 0) - bounds[0].as('px')), px((spec.y || 0) - bounds[1].as('px')));
            }
            layer.name = spec.name || ('图层 ' + (i + 1));
            if (spec.opacity !== undefined) layer.opacity = spec.opacity;
            layer.visible = spec.visible !== false;
            if (spec.locked) layer.allLocked = true;
            if (spec.reference || spec.group === '文字备份参考') group.visible = false;
            if (spec.visible !== false && !spec.reference) visibleActive = layer;
        }
        emptyLayer.remove();
        if (visibleActive) doc.activeLayer = visibleActive;

        app.preferences.typeUnits = TypeUnits.POINTS;
        var psdOpts = new PhotoshopSaveOptions();
        psdOpts.layers = true;
        psdOpts.embedColorProfile = true;
        doc.saveAs(file('design.psd'), psdOpts, false, Extension.LOWERCASE);
        png(doc, 'design.png');
        var jpgOpts = new JPEGSaveOptions();
        jpgOpts.quality = 12;
        jpgOpts.embedColorProfile = true;
        doc.saveAs(file('design.jpg'), jpgOpts, true, Extension.LOWERCASE);
        doc.close(SaveOptions.DONOTSAVECHANGES);
        doc = null;

        // Reopen PSD to verify real Photoshop editability (layer count, text editing, layer translation)
        doc = app.open(file('design.psd'));
        png(doc, 'reopened.png');
        var reopened = findLayers(doc, []);
        if (reopened.length !== job.layers.length) {
            throw Error('Layer count mismatch after reopen: ' + reopened.length + ' vs ' + job.layers.length);
        }
        var textEditCount = 0;
        var moved = false;
        for (var j = 0; j < reopened.length; j++) {
            var current = reopened[j];
            if (current.kind === LayerKind.TEXT) {
                var wasLocked = current.allLocked;
                current.allLocked = false;
                var orig = current.textItem.contents;
                current.textItem.contents = orig + '试';
                if (current.textItem.contents !== orig + '试') throw Error('Native text edit failed on ' + current.name);
                current.textItem.contents = orig;
                current.allLocked = wasLocked;
                textEditCount++;
            } else if (!moved && current.visible && current.opacity > 0 && !current.allLocked && current.parent.name !== '背景') {
                var left0 = current.bounds[0].as('px');
                current.translate(px(18), px(0));
                if (Math.abs(current.bounds[0].as('px') - left0 - 18) > 1.5) {
                    throw Error('Layer move failed on ' + current.name);
                }
                current.translate(px(-18), px(0));
                moved = true;
            }
        }
        lines.push('OK Photoshop ' + app.version);
        lines.push('Canvas ' + doc.width.as('px') + ' x ' + doc.height.as('px') + ', DPI ' + doc.resolution);
        lines.push('TotalLayers ' + reopened.length + ', NativeTextVerified ' + textEditCount + ', RasterMovedVerified ' + moved);
    } catch (error) {
        lines.push('ERROR ' + error + ' at line ' + (error.line || '?'));
    } finally {
        if (doc) doc.close(SaveOptions.DONOTSAVECHANGES);
        if (oldDocument) app.activeDocument = oldDocument;
        app.displayDialogs = oldDialogs;
        app.preferences.rulerUnits = oldRuler;
        app.preferences.typeUnits = oldType;
        status.encoding = 'UTF8';
        status.open('w');
        status.write(lines.join('\n') + '\nEND\n');
        status.close();
    }
}());
