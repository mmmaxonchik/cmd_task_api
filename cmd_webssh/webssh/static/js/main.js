/*jslint browser:true */
var jQuery;
var wssh = {};

function closeSuccessModal() {
    $('#success').css('display', 'none');
}

function closeErrorModal() {
    $('#errorModal').css('display', 'none');
}

function showErrorModal(message) {
    closeSuccessModal();
    $('#errorMessage').text(message);
    $('#errorModal').css('display', 'flex');
}

function showSuccessModal(message) {
    closeErrorModal();
    $('#successMessage').text(message);
    $('#successModal').css('display', 'flex');
}


jQuery(function($){
    var status = $('#status'),
        terminal = document.getElementById('terminal'),
        default_title = 'WebSSH',
        title_element = document.querySelector('title'),
        debug = false,
        DISCONNECTED = 0,
        CONNECTING = 1,
        CONNECTED = 2,
        state = DISCONNECTED,
        messages = {1: 'This client is connecting ...', 2: 'This client is already connected.'},
        style = {},
        custom_font = document.fonts ? document.fonts.values().next().value : undefined,
        default_fonts;

    function parse_xterm_style() {
        var text = $('.xterm-helpers style').text();
        var arr = text.split('xterm-normal-char{width:');
        style.width = parseFloat(arr[1]);
        arr = text.split('div{height:');
        style.height = parseFloat(arr[1]);
    }

    function get_cell_size(term) {
        style.width = term._core._renderService._renderer.dimensions.actualCellWidth;
        style.height = term._core._renderService._renderer.dimensions.actualCellHeight;
    }

    function toggle_fullscreen(term) {
        $('#terminal .terminal').toggleClass('fullscreen');
        term.fitAddon.fit();
    }

    function current_geometry(term) {
        if (!style.width || !style.height) {
            try {
                get_cell_size(term);
            } catch (TypeError) {
                parse_xterm_style();
            }
        }
        var cols = parseInt(window.innerWidth / style.width, 10) - 1;
        var rows = parseInt(window.innerHeight / style.height, 10);
        return {'cols': cols, 'rows': rows};
    }

    function resize_terminal(term) {
        var geometry = current_geometry(term);
        term.on_resize(geometry.cols, geometry.rows);
    }

    function set_background_color(term, color) {
        term.setOption('theme', { background: color });
    }

    function set_font_color(term, color) {
        term.setOption('theme', { foreground: color });
    }

    function custom_font_is_loaded() {
        if (!custom_font) {
            console.log('No custom font specified.');
            return false;
        }
        console.log('Status of custom font ' + custom_font.family + ': ' + custom_font.status);
        return custom_font.status === 'loaded';
    }

    function update_font_family(term) {
        if (term.font_family_updated) {
            console.log('Already using custom font family');
            return;
        }
        if (!default_fonts) {
            default_fonts = term.getOption('fontFamily');
        }
        if (custom_font_is_loaded()) {
            var new_fonts = custom_font.family + ', ' + default_fonts;
            term.setOption('fontFamily', new_fonts);
            term.font_family_updated = true;
            console.log('Using custom font family ' + new_fonts);
        }
    }

    function reset_font_family(term) {
        if (!term.font_family_updated) {
            console.log('Already using default font family');
            return;
        }
        if (default_fonts) {
            term.setOption('fontFamily', default_fonts);
            term.font_family_updated = false;
            console.log('Using default font family ' + default_fonts);
        }
    }

    function read_file_as_text(file, callback, decoder) {
        var reader = new window.FileReader();
        if (!decoder && window.TextDecoder) {
            decoder = new window.TextDecoder('utf-8', {'fatal': true});
        }
        reader.onload = function() {
            var text;
            try {
                text = decoder ? decoder.decode(reader.result) : reader.result;
            } catch (TypeError) {
                console.log('Decoding error happened.');
            }
            if (callback) {
                callback(text);
            }
        };
        reader.onerror = function(e) {
            console.error(e);
        };
        if (decoder) {
            reader.readAsArrayBuffer(file);
        } else {
            reader.readAsText(file, 'utf-8');
        }
    }

    function reset_wssh() {
        for (var name in wssh) {
            if (wssh.hasOwnProperty(name) && name !== 'connect') {
                delete wssh[name];
            }
        }
    }

    function log_status(text) {
        console.log(text);
        status.text(text);
    }

    function decode_uri_component(uri) {
        try {
            return decodeURIComponent(uri);
        } catch(e) {
            console.error(e);
            return '';
        }
    }

    function connect() {
        if (state !== DISCONNECTED) {
            log_status(messages[state]);
            return;
        }
        state = CONNECTING;
        log_status('Connecting...');
        $('#waiter').show();

        const urlParams = new URLSearchParams(window.location.search);
        const lab_id = urlParams.get('lab_id');
        const session_id = urlParams.get('session_id');
        if (!lab_id || !session_id) {
            showErrorModal('Missing required query parameters: lab_id or session_id');
            state = DISCONNECTED;
            $('#waiter').hide();
            return;
        }
        const ws_path = `/ws/${lab_id}/${session_id}`;
        const url = `ws:\\${wsUrl}${ws_path}`;

        var sock = new window.WebSocket(url),
            encoding = 'utf-8',
            decoder = window.TextDecoder ? new window.TextDecoder(encoding) : encoding,
            termOptions = {
                cursorBlink: true,
                theme: {
                    background: 'black',
                    foreground: 'white',
                    cursor: 'white'
                }
            };

        var term = new window.Terminal(termOptions);
        term.fitAddon = new window.FitAddon.FitAddon();
        term.loadAddon(term.fitAddon);

        function term_write(text) {
            if (term) {
                term.write(text);
                if (!term.resized) {
                    resize_terminal(term);
                    term.resized = true;
                }
            }
        }

        function set_encoding(new_encoding) {
            if (!new_encoding) {
                console.log('An encoding is required');
                return;
            }
            if (!window.TextDecoder) {
                decoder = new_encoding;
                encoding = decoder;
                console.log('Set encoding to ' + encoding);
            } else {
                try {
                    decoder = new window.TextDecoder(new_encoding);
                    encoding = decoder.encoding;
                    console.log('Set encoding to ' + encoding);
                } catch (RangeError) {
                    console.log('Unknown encoding ' + new_encoding);
                    return false;
                }
            }
        }

        wssh.set_encoding = set_encoding;
        wssh.geometry = function() {
            var geometry = current_geometry(term);
            console.log('Current window geometry: ' + JSON.stringify(geometry));
        };
        wssh.send = function(data) {
            if (!sock) {
                console.log('WebSocket was already closed');
                return;
            }
            if (typeof data !== 'string') {
                console.log('Only string is allowed');
                return;
            }
            try {
                JSON.parse(data);
                sock.send(data);
            } catch (SyntaxError) {
                data = data.trim() + '\r';
                sock.send(JSON.stringify({'data': data}));
            }
        };
        wssh.reset_encoding = function() {
            if (encoding === 'utf-8') {
                console.log('Already reset to utf-8');
            } else {
                set_encoding('utf-8');
            }
        };
        wssh.resize = function(cols, rows) {
            if (!term) {
                console.log('Terminal was already destroyed');
                return;
            }
            if (cols > 0 && rows > 0) {
                var geometry = current_geometry(term);
                if (cols <= geometry.cols && rows <= geometry.rows) {
                    term.on_resize(cols, rows);
                } else {
                    console.log('Unable to resize terminal to: ' + JSON.stringify({cols: cols, rows: rows}));
                }
            }
        };
        wssh.set_bgcolor = function(color) {
            set_background_color(term, color);
        };
        wssh.set_fontcolor = function(color) {
            set_font_color(term, color);
        };
        wssh.custom_font = function() {
            update_font_family(term);
        };
        wssh.default_font = function() {
            reset_font_family(term);
        };

        term.on_resize = function(cols, rows) {
            if (cols !== this.cols || rows !== this.rows) {
                console.log('Resizing terminal to: ' + JSON.stringify({cols: cols, rows: rows}));
                this.resize(cols, rows);
                sock.send(JSON.stringify({'resize': [cols, rows]}));
            }
        };

        term.onData(function(data) {
            sock.send(JSON.stringify({'data': data}));
        });

        sock.onopen = function() {
            term.open(terminal);
            toggle_fullscreen(term);
            update_font_family(term);
            term.focus();
            state = CONNECTED;
            title_element.text = default_title;
            $('#waiter').hide();
        };

        sock.onmessage = function(msg) {
            read_file_as_text(msg.data, term_write, decoder);
        };

        sock.onerror = function(e) {
            console.error(e);
            showErrorModal('WebSocket connection failed. Please check the server or your network.');
            state = DISCONNECTED;
            $('#waiter').hide();
        };

        sock.onclose = function(e) {
            term.dispose();
            term = undefined;
            sock = undefined;
            reset_wssh();
            if (e.code === 4444) {
                showSuccessModal(e.reason || 'WebSocket connection closed, wait for results.');
            } else {
                showErrorModal(e.reason || 'WebSocket connection closed unexpectedly.');
            }
            state = DISCONNECTED;
            title_element.text = default_title;
            $('#waiter').hide();
        };

        $(window).resize(function(){
            if (term) {
                resize_terminal(term);
            }
        });
    }

    wssh.connect = connect;

    connect();
});