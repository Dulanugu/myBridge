import firebase from "firebase";
import {config} from "./config.js";

export const firebaseApp = firebase.initializeApp(config);

// Database emulator is wired through config.databaseURL; auth needs this call.
// Passing the origin makes the SDK call the API prefixes nginx routes to 9099.
firebaseApp.auth().useEmulator(window.location.origin);

const Database = {
  auth: firebaseApp.auth(),
  onAuthChanged: callback => {
    firebaseApp.auth().onAuthStateChanged(user => {
      if (user) {
        callback(user);
      }
    });
  },
  getAuth: () => {
    return new Promise((resolve, reject) => {
      firebaseApp.auth().onAuthStateChanged(user => {
        if (user) {
          resolve(user);
        } else {
          reject(null);
        }
      });
    });
  },
  getNodeByPath: (path, action) => {
    return firebaseApp
      .database()
      .ref(path)
      .on("value", action);
  },
  pushDataByPath: (path, data) => {
    return firebaseApp
      .database()
      .ref(path)
      .push(data);
  },
  setNodeByPath: (path, data) => {
    return firebaseApp
      .database()
      .ref(path)
      .set(data);
  },
  getDataByPathOnce: (path, action) => {
    return firebaseApp
      .database()
      .ref(path)
      .once("value", action);
  },
  getNewChildKey: node => {
    return firebaseApp
      .database()
      .ref()
      .child(node)
      .push().key;
  },
  updateTableDataByID: (id, data) => {
    firebaseApp
      .database()
      .ref(`tables/${id}/`)
      .set(data);
  },
  updateTableGameDataByPath: (path, game) => {
    firebaseApp
      .database()
      .ref("tables/" + path)
      .set(game);
  },
  setTableListData: (id, data) => {
    firebaseApp
      .database()
      .ref(`tableList/${id}/`)
      .set(data);
  },
  getChatRoomById: id => {
    return new Promise((resolve, reject) => {
      Database.getNodeByPath(`chatroom/${id}/`, snapshot =>
        resolve(snapshot.val())
      );
    });
  },
  getTableByLinkId: linkId => {
    return new Promise((resolve, reject) => {
      Database.getNodeByPath(`tableList/${linkId}`, snapshot => {
        if (snapshot.val()) {
          return Database.getNodeByPath(
            `tables/${snapshot.val().id}/`,
            snapshot => resolve(snapshot.val())
          );
        } else {
          reject(null);
        }
      });
    });
  },
  signInWithEmailAndPassword: info => {
    let {email, password} = info;
    return firebaseApp.auth().signInWithEmailAndPassword(email, password);
  },
  signUp: (email, password, name, pushToDB) => {
    return Database.auth
      .createUserWithEmailAndPassword(email, password)
      .then(result => {
        const user = result.user;

        return user
          .updateProfile({
            displayName: name,
            email: email
          })
          .then(() =>
            Database.getDataByPathOnce(
              `users/${user.uid}`,
              snapshot => {
                if (!snapshot.val()) {
                  pushToDB(user);
                }
              }
            )
          )
          .then(() => user);
      });
  },
  getCurrentUser: () => {
    return new Promise((resolve, reject) => {
      Database.auth.onAuthStateChanged(user => {
        if (user) {
          Database.getDataByPathOnce(
            `users/${user.uid}`,
            snapshot => {
              resolve({user: user, userInfo: snapshot.val()});
            }
          );
        } else {
          reject(null);
        }
      });
    });
  }
};

export default Database;
