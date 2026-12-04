CREATE TABLE roomcategory (
    id SERIAL NOT NULL PRIMARY KEY,
    code VARCHAR(32) NOT NULL UNIQUE
);

CREATE TABLE dormitory (
    id SERIAL NOT NULL PRIMARY KEY,
    email VARCHAR(120) NOT NULL UNIQUE
);

CREATE TABLE frontdesknote (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    city VARCHAR(80) NOT NULL
);
CREATE INDEX frontdesknote_dormitory_id ON frontdesknote (dormitory_id);

CREATE TABLE amenity (
    id SERIAL NOT NULL PRIMARY KEY,
    name VARCHAR(64) NOT NULL UNIQUE
);

CREATE TABLE room (
    id SERIAL NOT NULL PRIMARY KEY,
    dormitory_id INTEGER NOT NULL REFERENCES dormitory(id) ON DELETE CASCADE,
    category_id INTEGER NOT NULL REFERENCES roomcategory(id)
);
CREATE INDEX room_dormitory_id ON room (dormitory_id);
CREATE INDEX room_category_id ON room (category_id);

CREATE TABLE roomamenity (
    room_id INTEGER NOT NULL REFERENCES room(id) ON DELETE CASCADE,
    amenity_id INTEGER NOT NULL REFERENCES amenity(id) ON DELETE CASCADE,
    PRIMARY KEY (room_id, amenity_id)
);
CREATE INDEX roomamenity_room_id ON roomamenity (room_id);
CREATE INDEX roomamenity_amenity_id ON roomamenity (amenity_id);
